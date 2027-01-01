"""`kubepulse remediate` from the command line: files, options, exit codes and a model over HTTP."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fixfixtures import World, s7, s14
from kubepulse.cli import main
from kubepulse.snapshot.writer import write_snapshot
from logfixtures import REASON, crash, crash_log

from conftest import S1_POSITIVE, SCHEMA_PATH, TEST_KB
from openaistub import StubProvider, completion, error
from remediationfixtures import as_content, s1_answer, s1_patch

KB = ["--kb", str(TEST_KB), "--schema", str(SCHEMA_PATH)]
S1 = ["remediate", "--snapshot", str(S1_POSITIVE), "--target", "1.24", *KB]
KEY = "sk-test-canary-do-not-print"


def incident(tmp_path: Path, world: World) -> list[str]:
    """The command for one stored incident: a snapshot directory and the API's answer."""
    folder, file = tmp_path / "snapshot", tmp_path / "incident.json"
    write_snapshot(folder, world.objects, source="fixture", server_version="v1.31.0")
    answer = {"status": 200, "body": {**world.incident, "changes": world.changes}}
    file.write_text(json.dumps(answer), encoding="utf-8")
    return ["remediate", "--snapshot", str(folder), "--incident", str(file)]


def pick(choice: str) -> Any:
    return completion(json.dumps({"reason": "It undoes the change.", "choice": choice, "citations": ["I1"]}))


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_finding_with_the_rules(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([*S1, "--by", "rules"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["case"]["kb_id"] == "k8s-1.24-kubeadm-master-label-removed"
    assert document["case"]["target_version"] == "1.24"
    (candidate,) = document["plan"]["candidates"]
    assert candidate["action"] == "accept_new_label"
    assert candidate["approvable"] is False  # nothing is allowed, so this is advice
    assert document["fix"]["patch"]["body"][-1]["path"] == "/spec/peerSelector"


def test_a_model_over_http_then_the_same_run_from_its_audit_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = incident(tmp_path, s14())
    key, audit = tmp_path / "key", tmp_path / "audit.jsonl"
    key.write_text(KEY, encoding="utf-8")
    out, fix = tmp_path / "result.json", tmp_path / "fix.json"
    with StubProvider([pick("A1")]) as stub:
        model = ["--base-url", stub.base_url, "--model", "stub", "--api-key-file", str(key)]
        files = ["--audit", str(audit), "--out", str(out), "--fix", str(fix)]
        assert main([*command, *model, *files, "--seed", "3"]) == 0
    (request,) = stub.requests
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.body["seed"] == 3
    document = read(out)
    assert document["choice"]["by"] == "model"
    assert read(fix) == document["fix"]
    written = "".join(p.read_text(encoding="utf-8") for p in (audit, out, fix)) + capsys.readouterr().err
    assert KEY not in written
    assert stub.base_url not in written

    again = tmp_path / "again.json"
    assert main([*command, "--replay", str(audit), "--seed", "3", "--out", str(again)]) == 0
    repeated = read(again)
    assert repeated["plan"] == document["plan"]
    for part in ("candidate_id", "explanation", "model"):
        assert repeated["choice"][part] == document["choice"][part]


@pytest.mark.parametrize("how", ["reason", "plain", None])
def test_a_second_try_over_http_and_from_its_audit_file(how: str | None, tmp_path: Path) -> None:
    same = [{"op": "replace", "path": "/spec/peerSelector", "value": "has(node-role.kubernetes.io/master)"}]
    answers = [completion(as_content(s1_answer(patch=s1_patch(same)))), completion(as_content(s1_answer()))]
    audit, out, fix = tmp_path / "audit.jsonl", tmp_path / "result.json", tmp_path / "fix.json"
    command = [*S1, "--mode", "text", *(["--second-try", how] if how else [])]
    with StubProvider(answers) as stub:
        model = ["--base-url", stub.base_url, "--model", "stub", "--audit", str(audit)]
        assert main([*command, *model, "--out", str(out), "--fix", str(fix)]) == 0
    document = read(out)
    assert document["settings"]["second_try"] == (how or "off")
    assert document["result"] == ("fix" if how else "rejected")
    assert len(stub.requests) == len(document["tries"]) == (2 if how else 1)
    assert len(audit.read_text(encoding="utf-8").splitlines()) == len(stub.requests)
    assert read(fix) == document["fix"]
    if how:
        assert [m["role"] for m in stub.requests[1].body["messages"]] == [
            "system",
            "user",
            "assistant",
            "user",
        ]

    again = tmp_path / "again.json"
    assert main([*command, "--replay", str(audit), "--out", str(again)]) == 0
    repeated = read(again)
    assert [t["validation"]["steps"] for t in repeated["tries"]] == [
        t["validation"]["steps"] for t in document["tries"]
    ]
    assert repeated["fix"]["patch"] == document["fix"]["patch"]


def test_a_failed_request_is_exit_1_with_the_result_and_every_request_on_record(tmp_path: Path) -> None:
    audit, out = tmp_path / "audit.jsonl", tmp_path / "result.json"
    with StubProvider([error(401)]) as stub:
        model = ["--base-url", stub.base_url, "--model", "stub", "--audit", str(audit), "--out", str(out)]
        assert main([*incident(tmp_path, s14()), *model]) == 1
    document = read(out)
    assert document["result"] == "no_answer"
    assert document["choice"]["by"] == "rules"
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert len(records) == len(stub.requests) == len(document["calls"])
    assert {r["outcome"] for r in records} == {"http_401"}


def test_no_request_without_a_record(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    nowhere = tmp_path / "missing" / "audit.jsonl"
    with StubProvider([pick("A1")]) as stub:
        model = ["--base-url", stub.base_url, "--model", "stub", "--audit", str(nowhere)]
        assert main([*incident(tmp_path, s14()), *model]) == 2
    assert stub.requests == []
    assert "audit.jsonl" in capsys.readouterr().err


def test_a_key_goes_only_where_it_cannot_be_read_on_the_way(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key, audit = tmp_path / "key", tmp_path / "audit.jsonl"
    key.write_text(KEY, encoding="utf-8")
    model = ["--model", "m", "--audit", str(audit), "--api-key-file", str(key)]
    assert main([*S1, "--base-url", "http://models.example.com/v1", *model]) == 2
    assert "https" in capsys.readouterr().err
    assert not audit.exists()


@pytest.mark.parametrize("content", [None, " \n"], ids=["missing", "empty"])
def test_a_key_file_without_a_key_is_refused(
    content: str | None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = tmp_path / "key"
    if content is not None:
        key.write_text(content, encoding="utf-8")
    with StubProvider([pick("A1")]) as stub:
        model = ["--base-url", stub.base_url, "--model", "m", "--audit", str(tmp_path / "audit.jsonl")]
        assert main([*S1, *model, "--api-key-file", str(key)]) == 2
    assert stub.requests == []
    assert "holds no API key" in capsys.readouterr().err


def test_a_broken_file_is_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    command = incident(tmp_path, s14())
    Path(command[-1]).write_text("kind: Incident", encoding="utf-8")
    assert main([*command, "--by", "rules"]) == 2
    assert "incident.json holds no JSON" in capsys.readouterr().err


def test_a_bug_does_not_look_like_a_wrong_option(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise ValueError("a bug")

    monkeypatch.setattr("kubepulse.fixes.command.plan_finding", broken)
    with pytest.raises(ValueError, match="a bug"):
        main([*S1, "--by", "rules"])


def test_no_fix_file_without_its_record(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fix, nowhere = tmp_path / "fix.json", tmp_path / "missing" / "result.json"
    assert main([*S1, "--by", "rules", "--fix", str(fix), "--out", str(nowhere)]) == 2
    assert "result.json" in capsys.readouterr().err
    assert not fix.exists()


def test_what_could_be_approved(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    command = [*incident(tmp_path, s7()), "--by", "rules"]
    assert main([*command, "--allow-namespace", "s7"]) == 0
    plan = json.loads(capsys.readouterr().out)["plan"]
    assert plan["plan_hash"]
    assert main([*command, "--allow-namespace", "kube-system"]) == 2
    assert "system namespace" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "why"),
    [
        ([], "say which model to ask"),
        (["--by", "model"], "say which model to ask"),
        (["--mode", "text"], "say which model to ask"),
        (["--by", "rules", "--none", "word"], "asks no model"),
        (["--by", "random", "--evidence", "object"], "asks no model"),
        (["--by", "rules", "--base-url", "http://x"], "asks no model"),
        (["--mode", "text", "--by", "rules"], "need --mode list"),
        (["--mode", "text", "--keep-dropped"], "need --mode list"),
        (["--replay", str(SCHEMA_PATH), "--second-try", "reason"], "needs --mode text"),
        (["--by", "rules", "--second-try", "off"], "needs --mode text"),
        (["--base-url", "http://x", "--model", "m"], "--audit"),
        (["--base-url", "http://x", "--audit", "a"], "needs --model"),
        (["--base-url", "x:8080", "--model", "m", "--audit", "a"], "http://"),
        (["--by", "rules", "--model", "m"], "belong to --base-url"),
        (["--replay", str(SCHEMA_PATH), "--api-key-file", "k"], "belong to --base-url"),
        (["--by", "rules", "--finding", "f_9"], "no finding has the id 'f_9'"),
        (["--by", "rules", "--fix", str(TEST_KB)], "exists already"),
        (["--replay", str(SCHEMA_PATH)], "neither"),
        (["--replay", "missing.jsonl"], "missing.jsonl"),
        (["--replay", str(SCHEMA_PATH), "--logs"], "--logs needs --incident"),
    ],
)
def test_options_that_make_no_sense_are_refused(
    options: list[str], why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*S1, *options]) == 2
    captured = capsys.readouterr()
    assert why in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("option", [["--logs"], []])
def test_the_log_patterns_of_the_file_go_to_the_model_only_when_asked(
    option: list[str], tmp_path: Path
) -> None:
    command = incident(tmp_path, crash(crash_log()))
    with StubProvider([pick("A1")]) as stub:
        model = ["--base-url", stub.base_url, "--model", "stub"]
        files = ["--audit", str(tmp_path / "audit.jsonl"), "--out", str(tmp_path / "result.json")]
        assert main([*command, *model, *files, *option]) == 0
    (request,) = stub.requests
    assert (REASON in json.dumps(request.body)) is bool(option)
    document = read(tmp_path / "result.json")
    assert document["settings"].get("log_patterns", False) is bool(option)
    assert document["calls"][0]["prompt_version"] == ("choose.v2" if option else "choose.v1")


def test_log_patterns_need_a_model_and_more_than_the_lowest_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = incident(tmp_path, crash(crash_log()))
    assert main([*command, "--by", "rules", "--logs"]) == 2
    assert "asks no model" in capsys.readouterr().err
    assert main([*command, "--replay", "x", "--evidence", "object", "--logs"]) == 2
    assert "an evidence level above object" in capsys.readouterr().err


def test_an_incident_has_no_target(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    command = incident(tmp_path, s14())
    assert main([*command, "--mode", "text", "--replay", "x", "--second-try", "reason"]) == 2
    assert "--target" in capsys.readouterr().err
    assert main([*command, "--by", "rules", "--finding", "f_1"]) == 2
    assert "belong to --target" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        main([*command, "--target", "1.24"])
    assert stopped.value.code == 2
