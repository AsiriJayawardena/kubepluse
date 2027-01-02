"""The test that was added after E3's results were known (PREREG E3, amendment of 2027-01-02, B)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from experiments.common import gates
from experiments.e3 import infer, session
from experiments.e3.after import compare, named
from experiments.e3.records import load_config, questions
from experiments.tests.test_e3 import answer_doc, put, verdict_doc, world

CONFIG = session.after_config()
PLAN = list(questions(CONFIG))


def test_only_the_question_differs_from_the_evaluation() -> None:
    plan = load_config()
    assert {k for k in plan if CONFIG[k] != plan[k]} == {"modes", "requests", "repeat"}
    assert {k: v for k, v in CONFIG["modes"].items() if k != "T"} == plan["modes"]
    asked_alike = {k: v for k, v in CONFIG["modes"]["T"].items() if k != "program"}
    assert asked_alike == plan["modes"]["U"]
    assert len(PLAN) == 80
    assert {q.case for q in PLAN} == {c["id"] for c in plan["cases"] if "A" in c["blocks"]}
    assert infer.wanted(CONFIG, "small", []) == PLAN  # nothing is asked twice


def test_the_line_is_the_title_and_names_no_fix() -> None:
    lines = named.lines()
    assert list(lines) == [q.case for q in PLAN if q.seed == 1]
    assert lines["c06"] == "kube-apiserver 1.25 stops serving node.k8s.io/v1beta1 RuntimeClass"
    assert not [x for x in lines.values() if any(w in x for w in ("instead", "replace", "use ", "should"))]


def test_the_product_is_asked_through_the_added_program(tmp_path: Path) -> None:
    mode_t = infer.command(CONFIG, PLAN[0], [], "http://x/v1", tmp_path / "a")
    assert mode_t[1:4] == ["-m", "experiments.e3.after.named", "remediate"]
    first = next(questions(load_config()))
    mode_u = infer.command(load_config(), first, [], "http://x/v1", tmp_path / "a")
    assert mode_u[1:4] == ["-m", "kubepulse.cli", "remediate"]
    assert mode_t[4:] == mode_u[4:]


def test_the_line_is_added_to_the_finding_and_to_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    from kubepulse import cli
    from kubepulse.remediation import pack

    finding = {"kb_id": "readiness-pdb-blocks-drain", "object": {"kind": "X"}, "message": "secret hint"}
    plain, seen = pack.finding_view, []
    monkeypatch.setattr(
        cli, "main", lambda argv: seen.append((argv, pack.finding_view(finding, "object"))) or 0
    )
    options = ["--kb", str(session.REPO / "kb"), "--evidence", "object"]
    assert named.main(["remediate", *options]) == 0
    argv, view = seen[0]
    assert argv == ["remediate", *options]
    assert view == {**plain(finding, "object"), "problem": named.lines()["c09"]}
    assert pack.finding_view is plain
    with pytest.raises(ValueError, match="belongs to the evidence level object"):
        named.main(["remediate", "--kb", "kb", "--evidence", "full"])


def test_it_is_a_run_of_its_own_and_the_gates_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    def run_gates(*args: Any, **kw: Any) -> list[gates.GateResult]:
        asked.append(kw)
        return [gates.GateResult("frozen_paths", len(asked) == 1, "changed")]

    monkeypatch.setattr(session.gates, "run_gates", run_gates)
    monkeypatch.setattr(session, "OUT", tmp_path)
    with session.open_session("after-x", "infer") as opened:
        assert opened.dir == tmp_path / "results/e3/after/after-x"
        assert opened.final  # its own model server, as in the evaluation
        assert opened.config["requests"] == CONFIG["requests"]
    assert "run_id" not in asked[0]  # no second evaluation run
    assert not (tmp_path / gates.E3_RUNS_REL).exists()
    with pytest.raises(session.RefusedError, match="the gates refuse"):
        session.open_session("after-y", "infer")


def added_run(tmp_path: Path, right: tuple[str, ...]) -> Path:
    run_dir = tmp_path / "after-x"
    put(run_dir / "manifest.json", {"run_id": "after-x"})
    for q in PLAN:
        doc = answer_doc(next(u for u in questions(load_config()) if (u.mode, u.case) == ("U", q.case)), "x")
        doc = answer_doc_for(doc, q.seed, "right" if q.case in right else "wrong")
        put(run_dir / "answers" / f"{q.id}.json", doc)
        for name in ("right", "wrong"):
            put(run_dir / "verdicts" / q.case / f"{name}-1.json", verdict_doc(name, name == "right"))
    return run_dir


def answer_doc_for(doc: dict[str, Any], seed: int, change: str) -> dict[str, Any]:
    doc["settings"]["seed"] = seed
    doc["fix"]["patch"]["body"] = {"spec": {"x": change}}
    return doc


def test_the_reading_follows_the_rule_that_was_fixed_before(tmp_path: Path, capsys: Any) -> None:
    cases = [c["id"] for c in CONFIG["cases"] if "A" in c["blocks"] and c["fix"]]
    main_run = world(tmp_path, lambda q: "right" if q.mode == "G" and q.case in cases[:8] else "wrong")
    nothing = compare.analyze(added_run(tmp_path / "1", ()), main_run)
    assert nothing["comparisons"]["T minus U, right"]["mean"] == 0
    assert nothing["reading"] == (
        "Naming the problem alone is not shown to help. The quotes, the objects around it and the release "
        "notes helped beyond that."
    )
    same = compare.analyze(added_run(tmp_path / "2", tuple(cases[:8])), main_run)
    assert same["reading"].startswith("Naming the problem made the model's changes right more often.")
    assert same["reading"].endswith("help beyond that is not shown.")

    run_dir = added_run(tmp_path / "3", ("c01",))
    assert compare.main([str(run_dir), str(main_run), "--out", str(tmp_path / "out")]) == 0
    assert "helped beyond that" in capsys.readouterr().out
    text = (tmp_path / "out" / "e3-added-cases.md").read_text(encoding="utf-8")
    assert "| c01 | label_removed | yes | 0/5 | 5/5 | 5/5 |" in text
    assert all(
        "Added after the results" in p.read_text(encoding="utf-8") for p in (tmp_path / "out").glob("*.md")
    )
    next((run_dir / "answers").rglob("*.json")).unlink()
    assert compare.main([str(run_dir), str(main_run), "--out", str(tmp_path / "out")]) == 2


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
