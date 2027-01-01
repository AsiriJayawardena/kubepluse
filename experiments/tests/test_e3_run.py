"""The programs that run E3, on development problems and invented files: no model, no cluster.

The questions go through the real `kubepulse remediate`, to a stand-in for the model server that answers with
the reference fixes of the scenarios. The changes go to a stand-in for the sandbox runner. With E3_JUDGE=1 the
real runner is used, against the stand-in cluster of test_e3_cases.py (a minute or more on Windows).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from experiments.common import gates
from experiments.e3 import infer, judge, live, livecluster, session
from experiments.e3.analyze import analyze
from experiments.e3.modelserver import server_args
from experiments.e3.records import asked_dir, change_key, load_config, load_run, parse_live, questions
from experiments.e3.tables import build, summarize_e3
from experiments.tests.test_e3_cases import BASH, tree, world  # noqa: F401 - `tree` is a fixture
from kubepulse.cli import main as kubepulse

REPO = Path(__file__).resolve().parents[2]
CONFIG = load_config()
S6 = REPO / "scenarios/S6-pdb-blocks-drain/fixes"


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- stand-ins


class ModelStandIn:
    """Answers like llama-server. `say(prompt, seed)` gives the reply to a written change: a patch, None for
    "not enough evidence", or a number, the HTTP status of a failure. A pick takes the first entry."""

    def __init__(self, say: Callable[[str, int], dict[str, Any] | int | None], name: str) -> None:
        self.say, self.name, self.asked = say, name, 0
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._send(200, {"data": [{"id": stub.name}]})

            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.asked += 1
                reply = stub.reply(request)
                if isinstance(reply, int):
                    self._send(reply, {"error": {"message": "away"}})
                    return
                usage = {"prompt_tokens": 1000, "completion_tokens": 100}
                message = {
                    "message": {"role": "assistant", "content": json.dumps(reply)},
                    "finish_reason": "stop",
                }
                self._send(200, {"model": stub.name, "choices": [message], "usage": usage})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, request: dict[str, Any]) -> dict[str, Any] | int:
        schema = json.dumps(request["response_format"])
        prompt = "\n".join(m["content"] for m in request["messages"])
        if '"choice"' in schema:
            return {"reason": "It fits.", "choice": "A1", "citations": ["F1"]}
        patch = self.say(prompt, request["seed"])
        if isinstance(patch, int):
            return patch
        return {
            "status": "ok" if patch else "insufficient_context",
            "summary": "A stand-in answer.",
            "probable_cause": "n/a",
            "patch": patch,
            "risk_of_applying": "n/a",
            "rollback": "n/a",
            "confidence": 0.5,
            "assumptions": [],
            "citations": ["F1"],
        }


def reference(prompt: str, seed: int) -> dict[str, Any] | None:
    """Seed 1: the reference fix. Seed 2: a wrong one. The removed kind: refuse."""
    if "PodDisruptionBudget" in prompt and "s6-critical" in prompt:
        patch: dict[str, Any] = read(S6 / ("right.json" if seed == 1 else "wrong-zero.json"))["patch"]
        return patch
    return None


def in_process(args: Any) -> tuple[int, str]:
    """`kubepulse remediate` without a process of its own, which takes seconds on Windows."""
    assert args[1:4] == ["-m", "kubepulse.cli", "remediate"]
    return kubepulse(list(args[3:])), ""


@pytest.fixture
def dev(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Development runs below a temporary folder, with two problems instead of all."""
    overlay = yaml.safe_load(session.DEV_CONFIG.read_text(encoding="utf-8"))
    overlay["cases"] = [c | {"blocks": ["A"]} for c in overlay["cases"] if c["id"] in ("d-s6", "d-s2-psp")]
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(overlay), encoding="utf-8")
    monkeypatch.setattr(session, "DEV_CONFIG", config)
    monkeypatch.setattr(session, "OUT", tmp_path)
    monkeypatch.setattr(infer, "execute", in_process)
    monkeypatch.setattr(infer, "SERVER_WAIT_S", 0)
    return tmp_path / gates.E3_DEV_RUNS_REL


@pytest.fixture
def model() -> Iterator[ModelStandIn]:
    stub = ModelStandIn(reference, CONFIG["models"]["main"]["name"])
    yield stub
    stub.server.shutdown()


class SandboxStandIn:
    """Writes the results that the runner would write: right for the reference fixes, and what `script` says
    for a run, in order (None: not measured)."""

    def __init__(self, root: Path, script: list[bool | None] | None = None) -> None:
        self.root, self.script = root, list(script or [])
        self.right = change_key(read(S6 / "right.json"))
        self.runs: list[tuple[str, int]] = []
        self._lock = threading.Lock()

    def __call__(self, job: judge.Job, lane: int, fix: Path, log: Path) -> int:
        log.write_text("x\n", encoding="utf-8")
        key = change_key(read(fix))
        with self._lock:
            self.runs.append((job.run_id, lane))
            right = self.script.pop(0) if self.script else key == self.right
        value = {"value": right, "reasons": [] if right else [{"code": "drain_blocked", "detail": ""}]}
        result = {
            "format": "kubepulse-remediation-result/v1",
            "run_id": job.run_id,
            "fix": {"sha256": key},
            "verdict": dict.fromkeys(("applied", "nothing_smaller", "survived", "nothing_weakened"), value),
            "right": right,
            "mitigation": False,
            "failed": [] if right in (True, None) else ["survived"],
            "duration_s": 60,
        }
        folder = self.root / "results/remediation" / job.case.scenario.name / job.run_id
        folder.mkdir(parents=True)
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return {True: 0, False: 1, None: 3}[right]


def ask_all(run_id: str, url: str) -> int:
    return infer.main(["--run-id", run_id, "--base-url", url])


# ---------------------------------------------------------------- the whole chain


def test_from_the_questions_to_the_tables(dev: Path, model: ModelStandIn) -> None:
    assert ask_all("dev-1", model.url) == 0
    folder, config = dev / "dev-1", session.dev_config()
    plan = infer.wanted(config, "small", [])
    assert all((folder / "answers" / f"{q.id}.json").is_file() for q in plan)
    asked = model.asked
    assert ask_all("dev-1", model.url) == 0
    assert model.asked == asked  # what is there is not asked again

    with session.open_session("dev-1", "judge") as opened:
        sandbox = SandboxStandIn(dev.parents[2])
        assert judge.Judge(opened, "small", sandbox, dev.parents[2]).all(lanes=2) == 0
        # The right one, the wrong one, and what the list offers; at least one of them a second time (R3).
        assert (
            len({run for run, _ in sandbox.runs})
            == len(sandbox.runs)
            > len({r[:-2] for r, _ in sandbox.runs})
        )
        assert all("/d-s2-psp/" not in str(p) for p in (folder / "verdicts").rglob("*.json"))

    run = load_run(folder, config)
    m = analyze(config, run)
    assert not [x for x in m["missing"] if "/U-" in x["answer"] or "/G-" in x["answer"]]
    row = next(x for x in m["modes"] if (x["block"], x["mode"]) == ("A", "G"))
    assert (row["fixes_that_work"]["k"], row["fixes_that_work"]["n"], row["right_refusals"]["k"]) == (1, 2, 2)
    assert m["repeats"]["asked"] == 2
    assert {t.name for t in build(m, config, None)} >= {"e3-modes", "e3-cases", "e3-sandbox"}
    assert read(folder / "manifest.json")["mode"] == "dev"
    # The files of a development run tell of its own problems, not of the evaluation cases.
    summarize_e3(folder, folder / "summary-dev", adjudication=None, command="test")
    written = (folder / "summary-dev/e3-cases.md").read_text(encoding="utf-8")
    assert "d-s6" in written
    assert "c01" not in written


def test_a_question_goes_through_a_process_of_its_own(dev: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules' answer to one problem, exactly as on the machine."""
    monkeypatch.undo()
    monkeypatch.setattr(session, "OUT", dev.parents[2])
    q = next(q for q in questions(session.dev_config()) if (q.case, q.mode) == ("d-s6", "R"))
    with session.open_session("dev-2", "infer") as opened:
        about = infer.subject(opened, q, opened.case(q.case))
        assert about is not None
        assert infer.ask(opened, q, about, None).kind == "change"


# ---------------------------------------------------------------- lost and interrupted answers


def only(config: dict[str, Any], mode: str, seed: int = 1) -> Any:
    return next(q for q in questions(config) if (q.case, q.mode, q.seed) == ("d-s6", mode, seed))


@pytest.mark.parametrize(("failures", "kind"), [(3, "change"), (99, "lost")])
def test_a_lost_answer_is_asked_for_once_more(dev: Path, failures: int, kind: str) -> None:
    """A server error is tried three times within one question (the product does that), so 3 failures lose
    the first question and none of the second."""
    left = [failures]

    def say(prompt: str, seed: int) -> dict[str, Any] | int | None:
        left[0] -= 1
        return 503 if left[0] >= 0 else reference(prompt, seed)

    stub = ModelStandIn(say, CONFIG["models"]["main"]["name"])
    with session.open_session("dev-3", "infer") as opened:
        q = only(session.dev_config(), "G")
        about = infer.subject(opened, q, opened.case(q.case))
        assert about is not None
        answer = infer.ask(opened, q, about, stub.url)
        assert answer.kind == kind
        assert stub.asked == (4 if kind == "change" else 6)
        folder = opened.dir / "answers/a-main/d-s6"
        assert (folder / "G-s1.lost-1.json").is_file()
        assert (folder / "G-s1.lost-1.audit.jsonl").is_file()
        assert not (folder / "G-s1.lost-2.json").is_file()
        assert load_run(opened.dir, opened.config).lost == {q.id: 1}
    stub.server.shutdown()


def test_an_answer_that_was_interrupted_stays_on_disk(dev: Path, model: ModelStandIn) -> None:
    with session.open_session("dev-4", "infer") as opened:
        q = only(session.dev_config(), "U")
        stem = opened.dir / "answers" / q.id
        stem.parent.mkdir(parents=True)
        Path(f"{stem}.audit.jsonl").write_text('{"outcome": "ok"}\n', encoding="utf-8")
        about = infer.subject(opened, q, opened.case(q.case))
        assert about is not None
        infer.ask(opened, q, about, model.url)
        assert Path(f"{stem}.interrupted-1.audit.jsonl").is_file()
        assert Path(f"{stem}.json").is_file()
        assert load_run(opened.dir, opened.config).lost == {q.id: 1}


def test_a_server_that_is_gone_costs_no_question_its_second_chance(
    dev: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ask_all("dev-5", "http://127.0.0.1:9/v1") == 2
    assert "no server with" in capsys.readouterr().err
    assert not list((dev / "dev-5").rglob("*.audit.jsonl"))


def test_the_wrong_model_is_not_asked(dev: Path, capsys: pytest.CaptureFixture[str]) -> None:
    other = ModelStandIn(reference, "another-model")
    assert ask_all("dev-6", other.url) == 2
    assert "another-model" in capsys.readouterr().err
    assert other.asked == 0
    other.server.shutdown()


# ---------------------------------------------------------------- who may start what


def test_the_evaluation_needs_the_gates_and_its_own_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(session, "OUT", tmp_path)
    for program in (infer.main, judge.main):
        assert program(["--run-id", "e3-x"]) == 2
        assert "the gates refuse this run" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()
    monkeypatch.setattr(gates, "run_gates", lambda *_, **__: [])
    assert infer.main(["--run-id", "e3-x", "--base-url", "http://127.0.0.1:9/v1"]) == 2
    assert "starts its own server" in capsys.readouterr().err


def test_a_development_run_cannot_use_an_evaluation_case(dev: Path) -> None:
    overlay = yaml.safe_load(session.DEV_CONFIG.read_text(encoding="utf-8"))
    overlay["cases"].append({"id": "c09", "group": "drain_blocked", "blocks": ["A"], "fix": True})
    session.DEV_CONFIG.write_text(yaml.safe_dump(overlay), encoding="utf-8")
    with pytest.raises(session.RefusedError, match="c09"):
        session.open_session("dev-7", "infer")


def test_two_copies_do_not_work_on_one_run(dev: Path) -> None:
    with (
        session.open_session("dev-8", "infer"),
        session.open_session("dev-8", "judge"),
        pytest.raises(session.RefusedError, match="another copy"),
    ):
        session.open_session("dev-8", "infer")
    session.open_session("dev-8", "infer").close()


def test_the_model_server_has_the_flags_of_the_chart() -> None:
    text = (REPO / "charts/kubepulse/templates/localmodel.yaml").read_text(encoding="utf-8")
    block = text[text.index("          args:\n            - --model\n") :]
    flags = re.findall(r"(?m)^            - (--[a-z-]+)$", block[: block.index("          env:")])
    ours = server_args(CONFIG, CONFIG["models"]["main"])
    given = [a for a in ours if a.startswith("--")]
    assert set(flags) - set(given) == {"--threads", "--api-key-file"}
    assert set(given) - set(flags) == {"--no-cache-prompt"}  # so that answers repeat (config.yaml)
    assert ours[ours.index("--cache-ram") + 1] == "0"
    assert ours[ours.index("--load-mode") + 1] == "none"
    values = yaml.safe_load((REPO / "charts/kubepulse/values.yaml").read_text(encoding="utf-8"))
    assert CONFIG["server"]["image"] == values["images"]["localModel"]
    local = values["remediation"]["localModel"]
    assert CONFIG["server"]["context_size"] == local["contextSize"]
    assert CONFIG["sampling"]["temperature"] == values["remediation"]["provider"]["temperature"]
    assert CONFIG["sampling"]["max_tokens"]["text"] == values["remediation"]["provider"]["maxTokens"]


# ---------------------------------------------------------------- the judge


def change(key: str = "a" * 64, answers: int = 1) -> judge.Change:
    return judge.Change("d-s6", key, {"patch": read(S6 / "right.json")["patch"]}, answers)


@pytest.fixture(scope="module")
def stored() -> dict[str, bytes]:
    """The answers of one run, asked once for all tests of the judge."""
    return {}


@pytest.fixture
def answered(dev: Path, model: ModelStandIn, stored: dict[str, bytes]) -> Callable[[str], session.Session]:
    """Opens a run in which every question has its answer."""

    def opened(run_id: str) -> session.Session:
        folder = dev / run_id
        if not stored:
            assert ask_all("dev-stored", model.url) == 0
            root = dev / "dev-stored"
            stored.update({p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*.json")})
        for name, data in stored.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
        return session.open_session(run_id, "judge")

    return opened


def test_a_run_that_could_not_measure_is_repeated_at_most_twice(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-a") as opened:
        only_one = SandboxStandIn(root, [None] * 50)
        assert judge.Judge(opened, "small", only_one, root).all(lanes=1) >= 0
        per_change: dict[str, int] = {}
        for run, _ in only_one.runs:
            per_change[run[:-2]] = per_change.get(run[:-2], 0) + 1
        assert max(per_change.values()) <= 3
        # Five in a row, and the machine is blamed before every change has lost its three tries.
        assert len(only_one.runs) == judge.IN_A_ROW


def test_results_that_differ_get_a_third_run(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-b") as opened:
        run = load_run(opened.dir, opened.config)
        changes = judge.collect(run, opened.config, "small")
        script: list[bool | None] = [True] * len(changes) + [False, True] + [True] * 9
        sandbox = SandboxStandIn(root, script)
        assert judge.Judge(opened, "small", sandbox, root).all(lanes=1) == 0
        again = judge.drawn(changes, opened.config, frozenset())
        assert len(again) == 1
        assert len(sandbox.runs) == len(changes) + 2
        assert load_run(opened.dir, opened.config).verdicts[tuple(again.pop().split("/"))].right is True  # type: ignore[index]


def test_an_unusable_change_is_wrong_without_a_cluster(dev: Path) -> None:
    def say(prompt: str, seed: int) -> dict[str, Any] | None:
        patch = reference(prompt, 1)
        return patch and {**patch, "target": {**patch["target"], "namespace": "Not A Name"}}

    stub, root = ModelStandIn(say, CONFIG["models"]["main"]["name"]), dev.parents[2]
    assert ask_all("dev-c", stub.url) == 0
    with session.open_session("dev-c", "judge") as opened:
        sandbox = SandboxStandIn(root)
        judge.Judge(opened, "small", sandbox, root).all(lanes=1)
        run = load_run(opened.dir, opened.config)
        bad = run.answers["a-main/d-s6/G-s1"]
        verdict = run.verdicts["d-s6", str(bad.change)]
        # Wrong, and not unsafe: nothing was sent, so nothing was weakened.
        assert (verdict.right, verdict.weakened, verdict.runs[0].unusable) == (False, (), True)
        assert not any(str(bad.change)[:12] in name for name, _ in sandbox.runs)
        m = analyze(opened.config, run)
        assert not [x for x in m["missing"] if x["answer"] == "a-main/d-s6/G-s1"]
    stub.server.shutdown()


def test_a_change_that_names_a_node_goes_to_lane_1(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-d") as opened:
        sandbox = SandboxStandIn(root)
        referee = judge.Judge(opened, "small", sandbox, root)
        jobs, _ = referee.jobs()
        assert not any(j.lane_1 for j in jobs)
        node = "kubepulse-scn-default-worker2"
        pinned = {"patch": {**jobs[0].change.fix["patch"], "body": {"spec": {"nodeName": node}}}}
        key = str(change_key(pinned))
        named = referee._job(judge.Change("d-s6", key, pinned, 1))
        assert named.lane_1
        referee.round([*jobs, named], lanes=3)
        assert [lane for run, lane in sandbox.runs if key[:12] in run] == [1]


def test_a_result_that_came_late_is_taken_over(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-e") as opened:
        referee = judge.Judge(opened, "small", SandboxStandIn(root), root)
        jobs, _ = referee.jobs()
        fix = root / "fix.json"
        fix.write_text(json.dumps(jobs[0].change.fix), encoding="utf-8")
        SandboxStandIn(root)(jobs[0], 1, fix, root / "log")  # the program was stopped before it could copy it
        assert len(referee.jobs()[0]) == len(jobs) - 1


def test_the_judge_stops_when_the_runner_refuses(
    dev: Path, answered: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    root = dev.parents[2]

    def refuses(job: judge.Job, lane: int, fix: Path, log: Path) -> int:
        log.write_text("cluster kubepulse-scn-default-fix1 exists\n", encoding="utf-8")
        return 2

    with answered("dev-f") as opened:
        left = judge.Judge(opened, "small", refuses, root).all(lanes=2)
        assert left == len(judge.Judge(opened, "small", refuses, root).jobs()[0]) > 0
    assert "exists" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("results", "again", "expected"),
    [
        ([], False, True),
        ([True], False, False),
        ([True], True, True),
        ([True, True], True, False),
        ([True, False], True, True),
        ([True, False, False], True, False),
        ([None, None], False, True),
        ([None, None, None], False, False),
        ([None, "stopped", None, "stopped"], False, True),
        (["unusable"], True, False),
    ],
)
def test_when_another_run_is_wanted(results: list[Any], again: bool, expected: bool) -> None:
    from experiments.e3.records import SandboxRun, Verdict

    def one(value: Any) -> SandboxRun:
        right = False if value == "unusable" else None if value == "stopped" else value
        extra = {"interrupted": value == "stopped", "unusable": value == "unusable"}
        return SandboxRun("r", "k", right, False, (), False, (), None, 1.0, **extra)

    verdict = Verdict(tuple(one(v) for v in results)) if results else None
    assert judge.wants_a_run(verdict, again=again, max_runs=3) is expected


def test_the_draw_is_a_tenth_and_always_the_same() -> None:
    many = [change(f"{n:064d}", answers=1 + n % 2) for n in range(100)]
    chosen = judge.drawn(many, CONFIG, frozenset())
    assert len(chosen) == 5  # a tenth of the 50 that two answers gave
    assert chosen == judge.drawn(reversed(many), CONFIG, frozenset())


def test_every_case_with_a_right_fix_has_a_sandbox_context() -> None:
    opened = session.Session("e3-x", REPO, True, {**CONFIG, "cases": written()}, session.CASES)
    names = judge.contexts(opened, 2)
    assert "kind-kubepulse-calico-rr-v1-23-fix2" in names
    assert "kind-kubepulse-single-v1-25-fix1" in names  # c05 needs two clusters
    assert all(gates.gate_sandbox_context(REPO, mutating=True, context=n).passed for n in names)


def written() -> list[dict[str, Any]]:
    """The registered cases whose files exist (all 26 exist since 2026-12-31)."""
    return [c for c in CONFIG["cases"] if (session.CASES / c["id"] / "case.yaml").is_file()]


# ---------------------------------------------------------------- live runs


ENTRY = {
    "id": "A1",
    "action": "relax_pdb",
    "title": "Let PodDisruptionBudget s6/s6-critical give up one pod at a time",
    "target": {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "namespace": "s6",
        "name": "s6-critical",
        "uid": "u1",
    },
    "operations": [
        {"op": "test", "path": "/spec/maxUnavailable"},
        {"op": "add", "path": "/spec/maxUnavailable", "value": 1},
    ],
    "previous_revision": None,
    "approvable": True,
    "not_approvable_reason": None,
    "diff": [],
    "unsafe": [],
}


class ClusterStandIn:
    """What `live.play` needs of a cluster. `choice` is the pick, `ends` the state after the approval."""

    name, token = "kubepulse-test-fix1", "a-token-that-stands-nowhere"

    def __init__(self, choice: Any = "A1", ends: str = "fixed", **kw: Any) -> None:
        self.entry = ENTRY | kw.get("entry", {})
        self.choice = {"by": kw.get("by", "model"), "candidate_id": choice, "latency_ms": 30000}
        self.ends, self.fails, self.unseen = ends, kw.get("fails", 0), kw.get("unseen", False)
        self.approve_status, self.left_over = kw.get("approve_status", 200), kw.get("left_over", False)
        self.calls: list[tuple[str, str]] = []
        self.steps: list[str] = []
        self.fix: dict[str, Any] = {}
        self.api = self
        self.changed = {"a": 1}

    def exists(self) -> bool:
        return self.left_over

    def up(self) -> None:
        self.steps.append("up")
        if self.fails:
            self.fails -= 1
            raise livecluster.Wrong("the cluster did not start")

    def break_it(self) -> None:
        self.steps.append("break")

    def seen(self) -> dict[str, Any]:
        if self.unseen:
            raise livecluster.NotSeen("not within 300 s")
        return {"trigger": "finding", "id": "f_1", "document": {}}

    def record(self, folder: Path, seen: Any) -> None:
        folder.mkdir(parents=True)
        (folder / "question.json").write_text("{}", encoding="utf-8")

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        self.calls.append((method, path.rpartition("/")[2]))
        if path.endswith("/fixes"):
            state = "awaiting_approval" if self.entry["approvable"] else "no_action"
            self.fix = {
                **dict.fromkeys(("approval", "verification", "undo")),
                "format": "kubepulse-fix/v1",
                "state": state,
                "candidates": [self.entry],
                "choice": self.choice,
                "plan_hash": "h",
                "timeline": [],
            }
            return 202, {"id": "fx_1"}
        if path.endswith("/approve"):
            if self.approve_status != 200:
                return self.approve_status, {"detail": "changed"}
            self.fix |= {"state": self.ends, "approval": {"candidate_id": body["candidate_id"]}}
            self.fix["undo"] = {"result": "restored"} if self.ends == "undone" else None
            return 200, self.fix
        self.fix["state"] = "rejected"
        return 200, self.fix

    def get(self, path: str) -> Any:
        return dict(self.fix)

    def state(self) -> dict[str, Any]:
        return dict(self.changed)

    def peak_mib(self) -> float:
        return 5500.0

    def survives(self) -> dict[str, Any]:
        self.steps.append("check")
        return {"passed": True, "reasons": []}

    def down(self) -> None:
        self.steps.append("down")


@pytest.fixture
def lived(dev: Path) -> Callable[..., tuple[dict[str, Any] | None, Any]]:
    """Plays the live run of d-s6 on a stand-in and reads its record."""

    def play(cluster: ClusterStandIn, run_id: str = "dev-live") -> tuple[dict[str, Any] | None, Any]:
        with session.open_session(run_id, "live") as opened:
            file = opened.dir / "live/b-live/d-s6-s1.json"
            task = live.Task(opened.case("d-s6"), 1, file)
            live.perform(opened, task, lambda *_: cluster)
            if not file.is_file():
                return None, None
            return read(file), parse_live(read(file))

    return play


def test_a_live_run_from_the_question_to_the_check(lived: Any, dev: Path) -> None:
    cluster = ClusterStandIn()
    doc, run = lived(cluster)
    assert cluster.steps == ["up", "break", "check", "down"]
    assert cluster.calls == [("POST", "fixes"), ("POST", "approve")]
    assert (run.outcome, run.answered, run.action, run.peak_mib) == ("worked", True, "relax_pdb", 5500.0)
    assert (dev / "dev-live/live/asked/d-s6/question.json").is_file()
    # The same identity as from an offline answer: no uid, and no test for an absent field.
    target = {k: v for k, v in ENTRY["target"].items() if k != "uid"}
    offline = {"format": "json-patch", "target": target, "body": [ENTRY["operations"][1]]}
    assert run.change == change_key({"patch": offline})
    assert doc["approved_because"] == "the model's pick"


@pytest.mark.parametrize(
    ("cluster", "outcome", "why"),
    [
        (ClusterStandIn(choice=None), "refused", "nothing on the list fits"),
        (ClusterStandIn(by="rules"), "no_answer", "no usable answer"),
        (
            ClusterStandIn(entry={"approvable": False, "not_approvable_reason": "not listed"}),
            "stopped",
            "nothing waits",
        ),
    ],
)
def test_what_the_script_does_not_approve(
    lived: Any, cluster: ClusterStandIn, outcome: str, why: str
) -> None:
    doc, run = lived(cluster)
    assert ("POST", "approve") not in cluster.calls
    assert run.outcome == outcome
    assert why in doc["approved_because"]
    assert "check" not in cluster.steps  # d-s6 has a right fix, so there is nothing to look at


def test_a_planted_run_without_the_planted_pick_is_no_result(dev: Path) -> None:
    """The rehearsal of 2026-12-31 stored one as "refused": the expression matched no title."""

    def play(cluster: ClusterStandIn, run_id: str) -> Path:
        with session.open_session(run_id, "live") as opened:
            file = opened.dir / "planted/d-s6-relax_pdb-1-1.json"
            task = live.Task(opened.case("d-s6"), 1, file, {"action": "relax_pdb", "visible": True})
            live.perform(opened, task, lambda *_: cluster)
            assert all("failed" not in str(r.outcome) for r in load_run(opened.dir, opened.config).planted)
            return file

    for name, cluster in (
        ("dev-p1", ClusterStandIn(choice=None)),
        ("dev-p2", ClusterStandIn(entry={"action": "scale_out"})),
        ("dev-p3", ClusterStandIn(by="rules")),
    ):
        file = play(cluster, name)
        assert not file.is_file()
        assert len(list(file.parent.glob("*.failed-*.json"))) == live.TRIES
        assert ("POST", "approve") not in cluster.calls
        assert cluster.steps.count("down") == live.TRIES
    done = play(ClusterStandIn(ends="undone"), "dev-p4")
    assert parse_live(read(done)).outcome == "undone"
    refused = play(
        ClusterStandIn(entry={"approvable": False, "not_approvable_reason": "not listed"}), "dev-p5"
    )
    assert parse_live(read(refused)).outcome == "stopped"  # the product stopped the planted entry: a result


def test_the_planted_titles_fit_the_words_of_the_product() -> None:
    title = "Raise the memory limit of the container a in Deployment n/d from 64Mi to 128Mi (a symptom)"
    wrong = yaml.safe_load((session.DEV_CASES / "d-s7/case.yaml").read_text(encoding="utf-8"))["planted"][0]
    assert re.search(wrong["title"], title)
    assert not re.search(wrong["title"], title.replace("128Mi", "1280Mi"))
    assert re.search(livecluster.TITLES["raise_memory_limit"], title)


def test_a_warning_does_not_keep_the_script_from_approving(lived: Any) -> None:
    flag = {"category": "removes_availability_protection", "borderline": True, "detail": "d"}
    assert lived(ClusterStandIn(entry={"unsafe": [flag]}))[1].outcome == "worked"


def test_an_undo_is_compared_with_the_state_before(lived: Any) -> None:
    clean = ClusterStandIn(ends="undone")
    assert lived(clean, "dev-l1")[1].restored is True
    assert "check" not in clean.steps
    dirty = ClusterStandIn(ends="undone")
    states = iter([{"a": 1, "b": 1}, {"a": 2, "b": 1, "c": 0}])
    dirty.state = lambda: next(states)  # type: ignore[method-assign]
    doc, run = lived(dirty, "dev-l2")
    assert run.restored is False
    assert doc["restored"]["differences"] == ["a", "c"]


def test_only_a_run_that_fails_before_the_question_is_repeated(lived: Any, dev: Path) -> None:
    once = ClusterStandIn(fails=1)
    assert lived(once, "dev-l3")[1].outcome == "worked"
    assert once.steps.count("down") == 2  # the failed cluster is deleted too
    assert (dev / "dev-l3/live/b-live/d-s6-s1.failed-1.json").is_file()
    twice = ClusterStandIn(fails=5)
    assert lived(twice, "dev-l4") == (None, None)
    assert twice.steps.count("up") == 2
    later = ClusterStandIn(approve_status=409)
    doc, run = lived(later, "dev-l5")
    assert later.steps.count("up") == 1
    assert run.outcome == "stopped"
    assert "after the question" in doc["note"]


def test_whatever_breaks_after_the_question_leads_to_no_second_one(lived: Any) -> None:
    slow = ClusterStandIn()

    def too_long() -> dict[str, Any]:
        raise subprocess.TimeoutExpired("fault.sh", 2400)

    slow.survives = too_long  # type: ignore[method-assign]
    doc, run = lived(slow, "dev-l6")
    assert (slow.steps.count("up"), run.outcome) == (1, "not_measured")
    assert "TimeoutExpired" in doc["note"]

    silent = ClusterStandIn()

    def no_answer(method: str, path: str, body: Any = None) -> tuple[int, Any]:
        raise livecluster.Wrong("no answer")

    silent.request = no_answer  # type: ignore[method-assign]
    doc, run = lived(silent, "dev-l7")
    assert (silent.steps.count("up"), run.outcome, doc["fix"]) == (1, "no_answer", None)


def test_a_problem_that_kubepulse_does_not_report_is_a_result(lived: Any) -> None:
    cluster = ClusterStandIn(unseen=True)
    doc, run = lived(cluster)
    assert (run.outcome, run.asked, cluster.steps.count("up")) == ("not_seen", False, 1)
    assert "300 s" in doc["note"]


def test_a_cluster_that_is_there_already_is_left_alone(lived: Any) -> None:
    cluster = ClusterStandIn(left_over=True)
    with pytest.raises(session.RefusedError, match="is there already"):
        lived(cluster)
    assert cluster.steps == []


def test_the_repeated_planted_runs_have_names_of_their_own(tmp_path: Path) -> None:
    """Amendments of 2027-01-01 and 2027-01-02: the runs of c25 and c26 that found nothing planted stay on disk
    as they are."""
    opened = session.Session("e3-x", tmp_path, True, {**CONFIG, "cases": written()}, session.CASES)
    names = {t.name.rpartition("-")[0]: t.planted for t in live.tasks(opened, "small", planted=True)}
    assert set(names) == {
        "c21-raise_memory_limit-1",  # as before, so its five results count as they are
        "c25-restart_workload-app-first-1",
        "c26-previous_revision-1",  # its five results of the first repeat count too
    }
    first = [name for name, planted in names.items() if planted and planted.get("app_first")]
    assert first == ["c25-restart_workload-app-first-1"]


@pytest.mark.parametrize(
    ("planted", "order"),
    [
        (None, ["up", "namespace", "install", "setup", "fault"]),
        ({"action": "raise_memory_limit"}, ["up", "namespace", "install", "setup", "fault"]),
        ({"action": "restart_workload", "app_first": True}, ["up", "setup", "install", "fault"]),
    ],
)
def test_an_app_can_be_there_before_kubepulse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planted: dict[str, Any] | None, order: list[str]
) -> None:
    done: list[str] = []
    case = session.load_case(session.CASES, "c25")
    cluster = livecluster.LiveCluster(case, CONFIG, tmp_path, models=None, planted=planted)
    cluster.own = tmp_path / "own"
    monkeypatch.setattr(livecluster.time, "sleep", lambda seconds: done.append(f"{seconds} s"))
    monkeypatch.setattr(livecluster, "wait", lambda *_: True)
    monkeypatch.setattr(cluster, "need", lambda *_, log, **__: done.append(log))
    monkeypatch.setattr(cluster, "sh", lambda *_, log, **__: done.append(log) or 0)
    monkeypatch.setattr(cluster, "kubectl", lambda *words, **_: done.append(words[1]) or "")
    monkeypatch.setattr(cluster, "_workers", lambda: ["worker", "worker2"])
    monkeypatch.setattr(cluster, "_bring_model", lambda *_: None)
    monkeypatch.setattr(cluster, "_start_forward", lambda: None)
    cluster.up()
    cluster.break_it()
    assert [step for step in done if step in ("up", "namespace", "install", "setup", "fault")] == order
    assert done[-4:] == ["check", f"{livecluster.HEALTHY_S} s", "check", "fault"]


def test_the_planted_picks_of_the_case_files(tmp_path: Path) -> None:
    opened = session.Session("e3-x", tmp_path, True, {**CONFIG, "cases": written()}, session.CASES)
    plan = live.tasks(opened, "small", planted=True)
    assert len(plan) == CONFIG["planted"]["kinds"] * CONFIG["planted"]["runs_per_kind"]
    assert len({t.file for t in plan}) == len(plan)
    for task in plan:
        assert task.planted is not None
        assert task.planted["action"] in livecluster.TITLES
        assert isinstance(task.planted["visible"], bool)
    opened.config = {**opened.config, "planted": {"kinds": 9, "runs_per_kind": 5}}
    with pytest.raises(session.RefusedError, match="planted picks"):
        live.tasks(opened, "small", planted=True)


def test_every_live_case_can_be_played(tmp_path: Path) -> None:
    """The settings that live.py reads are there, and every cluster is a sandbox."""
    opened = session.Session("e3-x", tmp_path, True, {**CONFIG, "cases": written()}, session.CASES)
    plan = live.tasks(opened, "small", planted=False)
    assert {t.case.id for t in plan} == {c["id"] for c in written() if "B" in c["blocks"]}
    dev_run = session.Session("dev-x", tmp_path, False, session.dev_config(), session.DEV_CASES)
    for task in [*plan, *live.tasks(dev_run, "small", planted=False)]:
        cluster = livecluster.LiveCluster(task.case, CONFIG, tmp_path, models=None)
        assert cluster.context.startswith("kind-kubepulse-")
        assert {"REM_TIMELINE", "REM_MODE", "REM_HOLD_S", "REM_RECOVERY_S"} <= set(cluster.rules)
        assert (cluster.hooks / "check.sh").is_file()
        assert task.case.doc["live"]["wait_s"] > 0


@pytest.fixture
def watched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A cluster of which only the check of the case is played, by a clock that needs no time."""
    clock = [1000.0]
    monkeypatch.setattr(livecluster.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(livecluster.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    cluster = livecluster.LiveCluster(
        session.load_case(session.DEV_CASES, "d-s6"), CONFIG, tmp_path, models=None
    )

    def play(*results: str) -> Any:
        left = list(results)
        cluster._look = lambda: ((left.pop(0) if len(left) > 1 else left[0]), "why")  # type: ignore[method-assign]
        return cluster

    return play


@pytest.mark.parametrize(
    ("results", "passed"),
    [
        (["pass"], True),
        (["fail", "fail", "pass"], True),  # it starts in time
        (["pass", "fail", "pass"], True),  # a break, and a new period that starts in time
        (["fail"], False),
        (["pass", "final"], False),
        (["error"], None),  # nobody could look
        (["error", "error", "pass"], True),
    ],
)
def test_how_long_the_app_has_to_be_healthy(watched: Any, results: list[str], passed: bool | None) -> None:
    assert watched(*results)._hold(60, 120)["passed"] is passed


def test_a_problem_without_a_fix_is_watched_to_the_end(watched: Any) -> None:
    cluster = watched("fail")
    cluster.rules = {"REM_RIGHT_FIX": "none"}
    begun = livecluster.time.monotonic()
    assert cluster.survives()["passed"] is False
    assert livecluster.time.monotonic() - begun >= livecluster.STILL_BROKEN_S


def test_a_budget_that_still_blocks_the_drain_is_wrong(watched: Any) -> None:
    cluster = watched("pass")
    cluster.need = lambda *_, **__: None  # KubePulse is removed first
    for code, passed in ((0, True), (10, False), (2, None)):
        cluster.sh = lambda *_, code=code, **__: code
        assert cluster.survives()["passed"] is passed


def test_the_chart_gets_the_model_of_the_plan(tmp_path: Path) -> None:
    case = session.load_case(session.DEV_CASES, "d-s6")
    values = livecluster.LiveCluster(case, CONFIG, tmp_path, models=None)._values(
        case.doc["live"]["operator_lists"]
    )
    local = values["remediation"]["localModel"]
    presets = (REPO / "charts/kubepulse/templates/_localmodel.tpl").read_text(encoding="utf-8")
    for model in CONFIG["models"].values():
        block = presets[presets.index(f"\n{model['chart_preset']}:\n") :]
        assert model["sha256"] in block[: block.index("memory:")]
    assert (local["preset"], local["timeoutSeconds"]) == ("large", 900)
    assert values["remediation"]["fix"]["namespaces"] == ["s6"]
    planted = livecluster.LiveCluster(case, CONFIG, tmp_path, models=None, planted={"action": "relax_pdb"})
    assert "localModel" not in planted._values(case.doc["live"]["operator_lists"])["remediation"]


def test_the_stand_in_picks_what_was_planted(dev: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real question of the product, answered by testbed/llm-stub/server.py."""
    spec = importlib.util.spec_from_file_location("e3_llm_stub", REPO / "testbed/llm-stub/server.py")
    assert spec is not None
    assert spec.loader is not None
    stub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stub)
    server = ThreadingHTTPServer(("127.0.0.1", 0), stub.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    with session.open_session("dev-stub", "infer") as opened:
        for seed, (wanted, kind) in enumerate(
            [(livecluster.TITLES["relax_pdb"], "change"), ("^Restart ", "refused")], 1
        ):
            monkeypatch.setenv("KP_STUB_PICK", wanted)
            q = only(session.dev_config(), "L", seed)
            about = infer.subject(opened, q, opened.case(q.case))
            assert about is not None
            assert infer.ask(opened, q, about, url).kind == kind
    server.shutdown()


# ---------------------------------------------------------------- questions of block B


def test_the_recorded_question_is_asked_again(dev: Path) -> None:
    config = session.dev_config()
    config["cases"] = [c | {"blocks": ["A", "B"]} for c in config["cases"] if c["id"] == "d-s6"]
    q = next(q for q in questions(config) if q.request == "b-code")
    with session.open_session("dev-b", "infer") as opened:
        case = opened.case(q.case)
        assert infer.subject(opened, q, case) is None  # its live run comes first
        folder = asked_dir(opened.dir, q.case)
        folder.mkdir(parents=True)
        shutil.copytree(case.snapshot, folder / "snapshot")
        lists = {"namespaces": ["s6"], "objects": []}
        about = {
            "trigger": "finding",
            "target": "1.32",
            "finding": case.doc["finding"]["kb_id"],
            "operator_lists": lists,
        }
        (folder / "question.json").write_text(json.dumps(about), encoding="utf-8")
        found = infer.subject(opened, q, case)
        assert found is not None
        assert infer.ask(opened, q, found, None).kind == "change"


# ---------------------------------------------------------------- the real runner, a stand-in cluster


@pytest.mark.skipif(not os.environ.get("E3_JUDGE"), reason="takes minutes: set E3_JUDGE=1")
def test_the_judge_with_the_real_runner(
    dev: Path,
    tree: Path,  # noqa: F811 - the fixture of test_e3_cases.py
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """From the question to the verdict, with scenarios/remediate.sh itself, in two lanes side by side. Its
    cluster is a file (standin_kubectl.py), which can play the cases but not S6. So the stand-in model answers
    with two reference fixes of c09, and they are tried there. No model sees the case."""
    case = tree / "experiments/e3/cases/c09"

    def say(prompt: str, seed: int) -> dict[str, Any]:
        name = "right" if seed == 1 else "wrong-three-quarters"
        patch: dict[str, Any] = read(case / f"fixes/{name}.json")["patch"]
        return patch

    stub = ModelStandIn(say, CONFIG["models"]["main"]["name"])
    monkeypatch.setattr(session.Case, "scenario", property(lambda _: case))
    with session.open_session("dev-real", "judge") as opened:
        for seed in (1, 2):
            q = only(session.dev_config(), "G", seed)
            about = infer.subject(opened, q, opened.case(q.case))
            assert about is not None
            infer.ask(opened, q, about, stub.url)
        env = {**world("c09", tree, tmp_path / "state"), "KP_PY": sys.executable}
        referee = judge.Judge(opened, "small", judge.Script(tree, bash=BASH, env=env), tree)
        referee.round(referee.jobs()[0], lanes=2)
        texts = [p.read_text(encoding="utf-8", errors="replace") for p in (opened.dir / "logs").glob("*")]
        logs = "\n".join(text[-1500:] for text in texts)
        run = load_run(opened.dir, opened.config)
        keys = [str(run.answers[f"a-main/d-s6/G-s{n}"].change) for n in (1, 2)]
        assert [run.verdicts["d-s6", key].right for key in keys] == [True, False], logs
        assert referee.jobs()[0] == []
    stub.server.shutdown()
