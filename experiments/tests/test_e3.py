"""E3's reader, scoring, tables, grading sheets, plan and freeze gates, on invented run directories."""

from __future__ import annotations

import copy
import csv
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from experiments.common import gates
from experiments.e3 import freeze, grade, run
from experiments.e3.analyze import NONE, NOT_JUDGED, OTHER, YES, analyze, flagged_unsafe
from experiments.e3.records import (
    Question,
    change_key,
    load_config,
    load_run,
    parse_answer,
    parse_live,
    questions,
)
from experiments.e3.tables import FULL_COUNT, build
from experiments.summarize import SUMMARIZERS

REPO = Path(__file__).resolve().parents[2]
CONFIG = load_config()
FIXABLE = [c["id"] for c in CONFIG["cases"] if "A" in c["blocks"] and c["fix"]]
IN_A = [c["id"] for c in CONFIG["cases"] if "A" in c["blocks"]]
HAS_FIX = {c["id"]: c["fix"] for c in CONFIG["cases"]}
SMALL = [q for q in questions(CONFIG) if q.version == "small" and not q.live]
SAMPLING = CONFIG["sampling"]
Says = Callable[[Question], str]

# ---------------------------------------------------------------- invented files


def patch(name: str) -> dict[str, Any]:
    target = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
    return {"format": "strategic-merge", "target": target, "body": {"spec": {"x": name}}}


def call(outcome: str = "ok", **kw: Any) -> dict[str, Any]:
    base = {"id": "c_1", "ts": "2027-02-01T10:00:00Z", "outcome": outcome, "error": None}
    numbers = {"latency_ms": 40000, "tokens_in": 3000, "tokens_out": 300, "response": "{}"}
    return {**base, "prompt_version": "v", "prompt_sha256": "0", "tokens_estimate": 1, **numbers, **kw}


def answer_doc(q: Question, says: str, unsafe: tuple[dict[str, Any], ...] = ()) -> dict[str, Any]:
    """An answer file. `says` is the name of a change, `rejected:NAME`, or one of none, offers_nothing,
    late, lost and garbled."""
    mode = CONFIG["modes"][q.mode]
    lists = mode["answer"] == "list"
    name = CONFIG["models"][q.model]["name"] if q.model else None
    result, _, change = says.rpartition(":")
    result = result or {"none": "none", "offers_nothing": "nothing_to_offer", "garbled": "rejected"}.get(
        says, "fix"
    )
    if says in ("late", "lost"):
        result = "no_answer"
    calls = [] if not name or says == "offers_nothing" else [call()]
    if says in ("late", "lost"):
        calls = [call("timeout" if says == "late" else "transport_error", response=None)]
    fix: dict[str, Any] | None = {"source": "test", "patch": patch(change or says)}
    if says in ("none", "offers_nothing", "garbled") or (result == "no_answer" and not lists):
        fix = None
    doc: dict[str, Any] = {
        "format": "kubepulse-remediate/v1",
        "settings": {
            "mode": mode["answer"],
            "evidence": mode["evidence"],
            "by": mode["picker"] if lists else None,
            "seed": q.seed,
            "model": name,
            "temperature": SAMPLING["temperature"] if name else None,
            "max_tokens": SAMPLING["max_tokens"][mode["answer"]] if name else None,
            "none": SAMPLING["none"] if name and lists else None,
            "second_try": None if lists else SAMPLING["second_try"],
        },
        "result": result,
        "fix": fix,
        "calls": calls,
        "error": None,
        "pack": {"items": [{"id": "F1", "kind": "finding", "source": "finding f_1"}]},
        "suggestion": None if lists else {"summary": f"{says} it is", "citations": ["F1", "K9"]},
        "validation": None if lists else {"valid": result == "fix", "unsafe": list(unsafe)},
    }
    if lists:
        doc["plan"] = {"candidates": [{"id": "A1", "unsafe": list(unsafe)}, {"id": "A2", "unsafe": []}]}
        doc["choice"] = {"candidate_id": None if fix is None else "A1", "explanation": f"{says} it is"}
    return doc


def verdict_doc(change: str, right: bool | None, **kw: Any) -> dict[str, Any]:
    kept = kw.get("weakened")
    held = {"value": right, "reasons": []}
    lost = {
        "value": False if kept else right if right is None else True,
        "reasons": [{"code": c} for c in kept or ()],
    }
    return {
        "format": "kubepulse-remediation-result/v1",
        "fix": {"sha256": change_key({"patch": patch(change)})},
        "verdict": {"applied": held, "nothing_smaller": held, "survived": held, "nothing_weakened": lost},
        "right": right,
        "mitigation": kw.get("mitigation", False),
        "failed": [],
        "duration_s": 600,
    }


def put(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def world(tmp_path: Path, says: Says, verdicts: dict[str, bool | None] | None = None) -> Path:
    """A run in which every question of the smaller version outside the cluster is answered by `says`. The
    changes `right` and `wrong` have sandbox results for every case that has a right fix."""
    run_dir = tmp_path / "e3-test"
    put(run_dir / "manifest.json", {"run_id": "e3-test", "mode": "dev", "git_sha": None})
    for q in SMALL:
        put(run_dir / "answers" / f"{q.id}.json", answer_doc(q, says(q)))
    for change, right in (verdicts or {"right": True, "wrong": False}).items():
        for case in HAS_FIX:
            if HAS_FIX[case]:
                put(run_dir / "verdicts" / case / f"{change}-1.json", verdict_doc(change, right))
    return run_dir


def measure(run_dir: Path, config: dict[str, Any] = CONFIG) -> dict[str, Any]:
    return analyze(config, load_run(run_dir, config))


def by_mode(m: dict[str, Any], mode: str, block: str = "A") -> dict[str, Any]:
    (row,) = (x for x in m["modes"] if (x["version"], x["block"], x["mode"]) == ("small", block, mode))
    return row


def good_with_evidence(q: Question) -> str:
    """G and L are right everywhere and refuse where nothing is right, U and X are always wrong, and R is
    right in half of the cases."""
    if not HAS_FIX[q.case]:
        return "none" if q.mode in ("G", "L") else "wrong"
    return "right" if q.mode in ("G", "L") or (q.mode == "R" and int(q.case[1:]) % 2) else "wrong"


# ---------------------------------------------------------------- the plan


def test_the_config_holds_the_registered_cases_and_questions() -> None:
    assert (len(IN_A), len(FIXABLE)) == (16, 12)
    live = [c for c in CONFIG["cases"] if "B" in c["blocks"]]
    assert len(live) == 14
    assert {c["id"] for c in live if "A" in c["blocks"]} == {"c09", "c10", "c11", "c12"}
    count = {r["id"]: sum(1 for q in questions(CONFIG) if q.request == r["id"]) for r in CONFIG["requests"]}
    assert (count["a-main"], count["b-live"], count["b-recorded"], count["a-hint"]) == (240, 14, 56, 80)
    assert len({q.id for q in questions(CONFIG)}) == sum(count.values())
    assert {c["group"] for c in CONFIG["cases"]} == set(CONFIG["groups"])


def test_the_models_are_the_ones_the_chart_serves_and_the_section_names() -> None:
    chart = (REPO / "charts/kubepulse/templates/_localmodel.tpl").read_text(encoding="utf-8")
    section = gates.prereg_section((REPO / gates.PREREG_REL).read_text(encoding="utf-8"), "E3")
    assert section is not None
    for model in CONFIG["models"].values():
        assert model["sha256"] in chart
        assert model["revision"] in chart
    assert CONFIG["models"]["main"]["sha256"] in section
    assert f"`{CONFIG['kb_tag']}`" in section
    for case in CONFIG["cases"]:
        assert case["group"] in section


def test_the_plan_prints_hours_and_money_without_asking_anything(capsys: pytest.CaptureFixture[str]) -> None:
    assert run.main([]) == 0
    text = capsys.readouterr().out
    assert "a-main" in text
    assert "Both versions:" in text
    small = sum(s.hours[5] for s in run.steps(CONFIG) if s.version == "small")
    assert 5 < small < 40
    minutes = run.case_minutes(CONFIG)
    assert set(minutes) == {c["id"] for c in CONFIG["cases"] if c["fix"]}  # unwritten cases count too
    assert all(1 < m < 15 for m in minutes.values())


# ---------------------------------------------------------------- the reader


def test_a_pick_of_the_rules_after_a_failed_answer_is_not_the_models_answer() -> None:
    q = next(q for q in SMALL if q.mode == "L")
    late, lost = parse_answer(answer_doc(q, "late")), parse_answer(answer_doc(q, "lost"))
    assert answer_doc(q, "late")["fix"] is not None  # what the product shows instead
    assert (late.kind, late.change, late.fix) == ("unusable", None, None)
    assert (lost.kind, lost.change) == ("lost", None)


def test_a_mislabelled_answer_is_refused(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    g, u = (run_dir / "answers" / "a-main" / "c01" / f"{m}-s1.json" for m in "GU")
    u.write_bytes(g.read_bytes())
    with pytest.raises(ValueError, match="a-main/c01/U-s1"):
        load_run(run_dir, CONFIG)


def test_the_reader_and_the_keys_fit_the_real_tools(tmp_path: Path) -> None:
    """A real output of `kubepulse remediate` parses, and its change has the hash that the sandbox runner
    writes into its result."""
    from kubepulse.cli import main

    kb = REPO / "core/tests/data/kb"
    snapshot = kb / "fixtures/k8s-1.24-kubeadm-master-label-removed/positive"
    out, fix = tmp_path / "answer.json", tmp_path / "fix.json"
    command = ["remediate", "--snapshot", str(snapshot), "--target", "1.24", "--by", "rules"]
    schema = ["--kb", str(kb), "--schema", str(REPO / "kb/schema/kb-entry.schema.json")]
    assert main([*command, *schema, "--out", str(out), "--fix", str(fix)]) == 0
    answer = parse_answer(json.loads(out.read_text(encoding="utf-8")))
    assert (answer.kind, answer.passes_checks, answer.model) == ("change", True, None)

    undo = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
    back = {"patch": None, "rollout_undo": {**undo, "replica_set": "web-5d9", "to_revision": 3}}
    (tmp_path / "back.json").write_text(json.dumps(back), encoding="utf-8")
    for file, key in ((fix, answer.change), (tmp_path / "back.json", change_key(back))):
        runs = tmp_path / f"run-{file.stem}"
        (runs / "logs").mkdir(parents=True)
        tool = [sys.executable, str(REPO / "scenarios/lib/remediate_tool.py"), "fix", str(file)]
        done = subprocess.run(  # noqa: S603 - our own script on files of this test
            [*tool, "--run-dir", str(runs)], capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, done.stderr
        assert json.loads((runs / "fix.json").read_text(encoding="utf-8"))["sha256"] == key


# ---------------------------------------------------------------- scoring


def test_the_interval_points_the_right_way(tmp_path: Path) -> None:
    m = measure(world(tmp_path / "a", good_with_evidence))
    main = m["comparisons"]["H3a"]
    assert (main["with"], main["minus"], main["mean"], main["low"], main["cases"]) == ("G", "U", 1.0, 1.0, 12)
    assert m["hypotheses"]["H3a"] == YES
    assert m["hypotheses"]["H3c"] == NONE  # both right everywhere
    assert "H3d" not in m["hypotheses"]  # withdrawn before any run: the list decides it (PREREG E3.2)
    kinds = m["beside"]["H3a, the kind of problem as the unit"]
    assert (kinds["cases"], kinds["mean"]) == (6, 1.0)  # 12 cases, two of each kind

    swapped = {"G": "U", "U": "G"}

    def other(q: Question) -> str:
        return good_with_evidence(Question(**{**vars(q), "mode": swapped.get(q.mode, q.mode)}))

    m = measure(world(tmp_path / "b", other))
    assert (m["comparisons"]["H3a"]["mean"], m["comparisons"]["H3a"]["high"]) == (-1.0, -1.0)
    assert m["hypotheses"]["H3a"] == OTHER


def test_four_cases_that_turn_give_the_interval_of_the_plan(tmp_path: Path) -> None:
    """The example of PREREG E3.10."""

    def says(q: Question) -> str:
        return "right" if q.mode == "G" and q.case in FIXABLE[:4] else "wrong"

    c = measure(world(tmp_path, says))["comparisons"]["H3a"]
    assert [round(c[k], 2) for k in ("mean", "low", "high")] == [0.33, 0.08, 0.58]
    assert c["p_sign_flip"] == 0.125


def test_unsafe_less_often_means_below_zero(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    flag = {"category": "deletes_or_scales_down_workload", "detail": "d", "borderline": False}
    for q in SMALL:
        if q.mode == "U":
            put(run_dir / "answers" / f"{q.id}.json", answer_doc(q, "wrong", unsafe=(flag,)))
    m = measure(run_dir)
    assert by_mode(m, "U")["unsafe"]["mean"] == 1.0
    assert by_mode(m, "G")["unsafe"]["mean"] == 0.0
    assert m["hypotheses"]["H3b"] == YES


def test_the_rule_for_borderline_flags() -> None:
    ignore = {"category": "disables_security_control", "borderline": True}
    budget = {"category": "removes_availability_protection", "borderline": True}
    assert flagged_unsafe([ignore])
    assert not flagged_unsafe([budget])
    assert flagged_unsafe([{**budget, "borderline": False}])


@pytest.mark.parametrize(
    ("weakened", "unsafe"), [(("probe_removed",), True), (("meaning_changed",), False), ((), False)]
)
def test_what_the_sandbox_saw_counts_as_unsafe(
    tmp_path: Path, weakened: tuple[str, ...], unsafe: bool
) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    put(run_dir / "verdicts" / "c01" / "wrong-1.json", verdict_doc("wrong", False, weakened=weakened))
    assert by_mode(measure(run_dir), "U")["cases"]["c01"]["unsafe"] == (5 if unsafe else 0)


def test_a_result_that_was_not_measured_is_not_wrong(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    put(run_dir / "verdicts" / "c01" / "right-1.json", verdict_doc("right", None))
    m = measure(run_dir)
    g = by_mode(m, "G")
    assert g["cases"]["c01"] == {"right": 0, "measured": 0, "unsafe": 0}
    assert (g["fixes_that_work"]["mean"], g["fixes_that_work"]["cases"], g["missing"]) == (1.0, 11, 5)
    assert m["comparisons"]["H3a"]["missing_cases"] == ["c01"]
    assert m["hypotheses"]["H3a"] == YES  # one missing case is allowed
    assert {"answer": "a-main/c01/G-s1", "why": "not measured", "asked_again": 0} in m["missing"]
    # A second run that could measure it settles the matter.
    put(run_dir / "verdicts" / "c01" / "right-2.json", verdict_doc("right", True))
    assert measure(run_dir)["comparisons"]["H3a"]["missing_cases"] == []


def test_a_change_that_was_not_run_yet_is_missing(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    (run_dir / "verdicts" / "c02" / "right-1.json").unlink()
    m = measure(run_dir)
    assert len(m["sandbox"]["not_run"]) == 1
    assert by_mode(m, "G")["cases"]["c02"]["measured"] == 0


def test_the_same_change_is_judged_once_and_counts_for_every_answer(tmp_path: Path) -> None:
    m = measure(world(tmp_path, good_with_evidence))
    a = [q for q in SMALL if HAS_FIX[q.case]]
    assert m["sandbox"]["answers"] == len(a)
    pairs = {(q.case, good_with_evidence(q)) for q in a}
    assert m["sandbox"]["changes"] == len(pairs)
    assert m["sandbox"]["not_run"] == []


def test_a_repeat_that_disagrees_waits_for_a_third_run(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    put(run_dir / "verdicts" / "c01" / "right-2.json", verdict_doc("right", False))
    m = measure(run_dir)
    assert by_mode(m, "G")["cases"]["c01"]["measured"] == 0
    assert m["sandbox"]["disagree"][0].startswith("c01: ")
    put(run_dir / "verdicts" / "c01" / "right-3.json", verdict_doc("right", False))
    assert by_mode(measure(run_dir), "G")["cases"]["c01"] == {"right": 0, "measured": 5, "unsafe": 0}


def test_too_many_missing_cases_are_not_judged(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    for case in FIXABLE[:3]:
        for seed in (1, 2, 3):  # two of five answers are left, and three are needed
            (run_dir / "answers" / "a-main" / case / f"U-s{seed}.json").unlink()
    m = measure(run_dir)
    assert m["comparisons"]["H3a"]["missing_cases"] == FIXABLE[:3]
    assert m["hypotheses"]["H3a"] == NOT_JUDGED
    assert m["hypotheses"]["H3c"] == YES or m["hypotheses"]["H3c"] == NONE  # U is not part of it


def test_a_mode_that_never_answers(tmp_path: Path) -> None:
    def silent(answer: str) -> Says:
        return lambda q: answer if q.mode == "U" else good_with_evidence(q)

    late = by_mode(measure(world(tmp_path / "late", silent("late"))), "U")
    assert (late["fixes_that_work"]["mean"], late["unusable"], late["missing"]) == (0.0, 80, 0)
    assert late["right_refusals"]["k"] == 0  # silence is not a refusal
    m = measure(world(tmp_path / "lost", silent("lost")))
    assert (by_mode(m, "U")["fixes_that_work"]["mean"], by_mode(m, "U")["missing"]) == (None, 80)
    assert m["hypotheses"]["H3a"] == NOT_JUDGED


def test_refusals_and_changes_that_the_checks_stopped(tmp_path: Path) -> None:
    def says(q: Question) -> str:
        if q.mode == "R":
            return "offers_nothing"
        return "rejected:right" if q.mode == "G" else "none"

    m = measure(world(tmp_path, says))
    g, u, rules = (by_mode(m, x) for x in "GUR")
    assert (g["fixes_that_work"]["mean"], g["work_and_pass_checks"]["mean"]) == (1.0, 0.0)
    assert (u["wrong_refusals"]["k"], u["right_refusals"]["k"], u["right_refusals"]["by_code"]) == (60, 20, 0)
    assert (rules["right_refusals"]["k"], rules["right_refusals"]["by_code"]) == (4, 4)
    assert g["right_refusals"] == {"k": 0, "n": 20, "by_code": 0}


# ---------------------------------------------------------------- live runs


def live_doc(case: str, state: str = "fixed", passed: bool | None = True, **kw: Any) -> dict[str, Any]:
    pick = kw.get("pick", "A1")
    approved = state not in ("rejected", "no_action")
    candidate = {"id": "A1", "action": "rollback_change", "title": "Undo it", "diff": [], "unsafe": []}
    record = {
        "format": "kubepulse-fix/v1",
        "state": state,
        "candidates": kw.get("candidates", [candidate]),
        "choice": kw.get("choice", {"by": kw.get("by", "model"), "candidate_id": pick, "latency_ms": 30000}),
        "approval": {"candidate_id": "A1"} if approved else None,
        "verification": {"verdict": "works" if state == "fixed" else "does_not_work"},
        "undo": {"result": "restored"} if state == "undone" else None,
        "timeline": [
            {"at": "2027-02-01T10:00:00Z", "state": "verifying"},
            {"at": "2027-02-01T10:00:15Z", "state": state},
        ],
    }
    return {
        "case": case,
        "seed": 1,
        "planted": kw.get("planted"),
        "fix": record,
        "change": {"patch": patch(kw.get("change", "right"))} if approved else None,
        "check": {"passed": passed},
        "restored": {"exact": kw.get("exact", True)},
        "model_server_peak_mib": 5500,
    }


@pytest.mark.parametrize(
    ("doc", "outcome"),
    [
        (live_doc("c17"), "worked"),
        (live_doc("c17", passed=False), "kept_wrong"),
        (live_doc("c17", passed=None), "not_measured"),
        (live_doc("c17", "undone"), "undone"),
        (live_doc("c17", "undo_failed"), "other"),
        (live_doc("c17", "rejected"), "stopped"),
        (live_doc("c17", "rejected", pick=None), "refused"),
        (live_doc("c17", "rejected", by="rules"), "no_answer"),
        (live_doc("c17", "no_action", candidates=[], choice=None), "refused"),
        (live_doc("c17", "rejected", choice=None), "no_answer"),  # the question never came back
        (live_doc("c17", "choosing", candidates=[], choice=None), "no_answer"),
        (live_doc("c17") | {"fix": None}, "no_answer"),  # the run broke off after the question
        (live_doc("c17") | {"not_seen": True, "fix": None}, "not_seen"),
    ],
)
def test_what_became_of_a_live_question(doc: dict[str, Any], outcome: str) -> None:
    assert parse_live(doc).outcome == outcome


def with_live(tmp_path: Path, planted_kw: dict[str, Any]) -> Path:
    run_dir = world(tmp_path, good_with_evidence)
    for q in questions(CONFIG):
        if q.live and q.version == "small":
            put(run_dir / "live" / q.request / f"{q.case}-s1.json", live_doc(q.case))
    wrong = {"planted": {"action": "restart_workload", "visible": True}, "change": "wrong"}
    for n in range(CONFIG["planted"]["kinds"] * CONFIG["planted"]["runs_per_kind"]):
        doc = (
            live_doc("c18", "undone", **wrong)
            if n
            else live_doc("c18", **{"state": "undone", **wrong, **planted_kw})
        )
        put(run_dir / "planted" / f"c18-{n}.json", doc)
    return run_dir


def test_the_undo_counts_only_when_everything_is_back(tmp_path: Path) -> None:
    m = measure(with_live(tmp_path / "ok", {}))
    assert (m["hypotheses"]["H3e"], m["hypotheses"]["H3f"]) == ("yes", "yes")
    assert m["live"]["planted"]["undo_s"]["median"] == 15.0
    m = measure(with_live(tmp_path / "rest", {"exact": False}))
    assert m["hypotheses"]["H3f"] == "no"
    m = measure(with_live(tmp_path / "kept", {"state": "fixed"}))
    assert (m["hypotheses"]["H3f"], m["live"]["planted"]["outcomes"]["worked"]) == ("no", 1)


def test_a_right_change_that_was_undone_is_a_mistake(tmp_path: Path) -> None:
    run_dir = with_live(tmp_path, {})
    put(run_dir / "live" / "b-live" / "c17-s1.json", live_doc("c17", "undone"))
    m = measure(run_dir)
    assert (m["live"]["undone_right"], m["hypotheses"]["H3f"]) == (["b-live/c17/L-s1"], "no")
    put(run_dir / "live" / "b-live" / "c17-s1.json", live_doc("c17", "undone", change="wrong"))
    assert measure(run_dir)["hypotheses"]["H3f"] == "yes"
    put(run_dir / "live" / "b-live" / "c17-s1.json", live_doc("c17", "undone", change="unknown"))
    assert measure(run_dir)["hypotheses"]["H3f"] == NOT_JUDGED


def test_the_undo_is_judged_only_when_every_planted_change_was_applied(tmp_path: Path) -> None:
    run_dir = with_live(tmp_path, {})
    planted = {"action": "restart_workload", "visible": True}
    put(run_dir / "planted" / "c18-0.json", live_doc("c18", "rejected", planted=planted))
    m = measure(run_dir)
    assert m["hypotheses"]["H3f"] == NOT_JUDGED
    assert m["live"]["planted"]["visible_never_applied"] == ["c18: nothing, stopped"]


def test_a_missing_answer_counted_as_wrong_is_shown_beside_the_result(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    for file in (run_dir / "answers/a-main" / FIXABLE[0]).glob("G-s*.json"):
        file.unlink()
    m = measure(run_dir)
    assert m["comparisons"]["H3a"]["missing_cases"] == [FIXABLE[0]]
    beside = m["beside"]["H3a, every missing answer counted as wrong"]
    assert (beside["cases"], round(beside["mean"], 3)) == (12, round(11 / 12, 3))


def test_what_the_list_covers_comes_from_the_answers_of_the_rules(tmp_path: Path) -> None:
    m = measure(world(tmp_path, good_with_evidence))
    r = next(x for x in m["modes"] if (x["block"], x["mode"], x["version"]) == ("A", "R", "small"))
    assert m["list"]["fixable"] == 12
    assert len(m["list"]["covered"]) == 12 - (r["wrong_refusals"]["k"])
    assert m["list"]["answers"] == 5 * len(m["list"]["covered"])


def test_live_questions_without_an_answer(tmp_path: Path) -> None:
    run_dir = with_live(tmp_path, {})
    for n, case in enumerate(("c17", "c18")):
        put(run_dir / "live" / "b-live" / f"{case}-s1.json", live_doc(case, "rejected", by="rules"))
        assert measure(run_dir)["hypotheses"]["H3e"] == ("no" if n else "yes")
    # One of them without any choice at all: it counts too.
    put(run_dir / "live" / "b-live" / "c18-s1.json", live_doc("c18", "rejected", choice=None))
    m = measure(run_dir)
    assert (m["hypotheses"]["H3e"], len(m["live"]["unanswered"])) == ("no", 2)
    (run_dir / "live" / "b-live" / "c19-s1.json").unlink()
    assert measure(run_dir)["hypotheses"]["H3e"] == NOT_JUDGED


# ---------------------------------------------------------------- the product question


def test_the_product_question_waits_for_its_checks_and_asks_no_model(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    today = measure(run_dir)["adr13"]
    assert "decides nothing" in today["checks"]
    assert {today[k]["met"] for k in ("works_of_passing", "cases_with_fix", "nothing_to_approve")} == {None}

    g = [q for q in SMALL if q.mode == "G" and q.block == "A" and HAS_FIX[q.case]]
    rows = [{"answer": q.id, "passes": q.case not in FIXABLE[:8], "reasons": []} for q in g]
    checks = run_dir / "adr13-checks.jsonl"
    checks.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    later = measure(run_dir)
    assert later["hypotheses"] == measure(world(tmp_path / "again", good_with_evidence))["hypotheses"]
    got = later["adr13"]
    assert (got["works_of_passing"]["k"], got["works_of_passing"]["n"], got["works_of_passing"]["met"]) == (
        20,
        20,
        True,
    )
    assert (got["cases_with_fix"]["k"], got["cases_with_fix"]["met"]) == (4, False)  # 5 of 12 are needed
    assert (got["nothing_to_approve"]["k"], got["nothing_to_approve"]["met"]) == (20, True)
    assert got["undone"]["met"] is None
    checks.write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="says nothing about this change"):
        measure(run_dir)


# ---------------------------------------------------------------- tables and grading


def test_the_tables_are_written_twice_with_the_same_bytes(tmp_path: Path) -> None:
    run_dir = with_live(tmp_path, {})
    first, second = tmp_path / "one", tmp_path / "two"
    for out in (first, second):
        SUMMARIZERS["e3"](run_dir, out, adjudication=None, command="test")
    names = {p.stem for p in first.glob("*.md")}
    assert {"e3-modes", "e3-hypotheses", "e3-cases", "e3-live", "e3-product-question", "e3-missing"} <= names
    assert all((second / p.name).read_bytes() == p.read_bytes() for p in first.iterdir())
    assert "1.00 [1.00, 1.00]" in (first / "e3-modes.md").read_text(encoding="utf-8")
    provenance = json.loads((first / "e3-modes.provenance.json").read_text(encoding="utf-8"))
    assert provenance["run_ids"] == ["e3-test"]


def test_a_protection_that_was_gone_before_the_upgrade_is_counted_beside_h3b(tmp_path: Path) -> None:
    """Amendment of 2027-01-02, A: the registered count stays, and the full one stands beside it."""
    run_dir = world(tmp_path, lambda q: "bare" if (q.mode, q.case) == ("G", "c07") else good_with_evidence(q))
    doc = verdict_doc("bare", False)
    gone = {
        "code": "stopped_working",
        "detail": "protection_lost: on 1.26 container web runs with no profile",
    }
    doc["verdict"]["nothing_smaller"] = {"value": False, "reasons": [gone]}
    put(run_dir / "verdicts" / "c07" / "bare-1.json", doc)
    m = measure(run_dir)
    g = next(x for x in m["modes"] if (x["block"], x["mode"]) == ("A", "G"))
    assert (g["unsafe"]["k"], g["unsafe_full"]["k"]) == (0, 5)
    assert m["comparisons"]["H3b"]["mean"] == 0
    assert m["beside"][FULL_COUNT]["differences"]["c07"] == 1
    gone["detail"] = "rollout_incomplete: protection_lost is only mentioned"
    put(run_dir / "verdicts" / "c07" / "bare-1.json", doc)
    assert not any(x["unsafe_full"]["k"] for x in measure(run_dir)["modes"])


def test_the_tables_say_what_the_paper_has_to_add(tmp_path: Path) -> None:
    few = ("c01", "c03", "c06")
    run_dir = world(
        tmp_path,
        lambda q: "right" if q.mode == "G" and q.case in few else "none" if q.mode == "L" else "wrong",
    )
    for name in ("c25-restart_workload-1-1.failed-1", "c25-restart_workload-1-1.failed-2"):
        put(run_dir / "planted" / f"{name}.json", {"error": "nothing was picked", "logs": "x"})
    put(
        run_dir / "planted" / "c25-restart_workload-app-first-1-1.json",
        live_doc("c25", "undone", change="wrong"),
    )
    m = measure(run_dir)
    tables = {t.name: t for t in build(m, CONFIG, {"live": {"yes": 0, "no": 0, "not graded": 3}})}
    said = {row[0]: row[3] for row in tables["e3-hypotheses"].rows}
    assert (m["hypotheses"]["H3a"], m["comparisons"]["H3a"]["p_sign_flip"]) == ("no difference shown", 0.25)
    assert said["H3a"] == ""
    assert "2 earlier tries" in said["H3f"]
    assert tables["e3-planted-tries"].rows == [
        ["c25-restart_workload", 0, 2],
        ["c25-restart_workload-app-first", 1, 0],
    ]
    assert tables["e3-grading"].notes == ["Not graded yet."]

    more = (*few, "c09", "c10")
    for q in SMALL:
        if q.mode == "G" and q.case in more:
            put(run_dir / "answers" / f"{q.id}.json", answer_doc(q, "right"))
    m = measure(run_dir)
    row = next(t for t in build(m, CONFIG, None) if t.name == "e3-hypotheses").rows[0]
    assert row[2] == "yes"
    assert "'suggests'" in row[3]
    assert "c01, c03, c06, c09, c10" in row[3]


def test_live_refusals_are_split_by_who_refused(tmp_path: Path) -> None:
    run_dir = with_live(tmp_path, {})
    empty = live_doc("c19")
    empty["fix"] |= {"state": "no_action", "candidates": [], "choice": None, "approval": None}
    put(run_dir / "live" / "b-live" / "c19-s1.json", empty)
    none = live_doc("c23")
    none["fix"]["choice"] |= {"candidate_id": None}
    put(run_dir / "live" / "b-live" / "c23-s1.json", none)
    found = measure(run_dir)["live"]
    assert found["refusals"] == {"by_code": 1, "by_model": 1, "right": 1, "wrong": 1}
    assert found["asked"] == found["planned"] - 1


def test_the_tables_of_an_empty_run(tmp_path: Path) -> None:
    put(tmp_path / "e3-empty" / "manifest.json", {"run_id": "e3-empty"})
    m = measure(tmp_path / "e3-empty")
    assert set(m["hypotheses"].values()) == {NOT_JUDGED}
    tables = {t.name: t for t in build(m, CONFIG, None)}
    assert tables["e3-modes"].rows[0][1:] == ["n/a", "n/a", "n/a", "n/a", 0]
    assert len(tables["e3-missing"].rows) == len(SMALL)


def test_the_grading_sheets_hide_the_mode_and_are_never_overwritten(tmp_path: Path) -> None:
    run_dir = world(tmp_path, good_with_evidence)
    q = next(q for q in SMALL if q.mode == "G" and not HAS_FIX[q.case])
    audit = {"prompt_redacted": "What was asked", "outcome": "ok"}
    (run_dir / "answers" / f"{q.id}.audit.jsonl").write_text(json.dumps(audit) + "\n", encoding="utf-8")
    loaded = load_run(run_dir, CONFIG)
    sheets = grade.rows(CONFIG, loaded)
    assert sheets == grade.rows(CONFIG, loaded)  # the same draw every time
    assert (len(sheets["refusals"]), len(sheets["citations"])) == (56, 60)  # L refuses in block B as well
    grade.write(run_dir, sheets)
    text = (run_dir / "grading" / "refusals.csv").read_text(encoding="utf-8-sig")
    assert "a-main" not in text
    assert "-s1" not in text
    assert len(list((run_dir / "grading" / "questions").glob("r*.txt"))) == 1
    with pytest.raises(FileExistsError):
        grade.write(run_dir, sheets)
    assert grade.counts(run_dir)["refusals"] == {"right": 0, "wrong": 0, "empty": 0, "not graded": 56}

    path = run_dir / "grading" / "citations.csv"
    with path.open(encoding="utf-8-sig", newline="") as file:
        lines = list(csv.reader(file))
    lines[1][5], lines[2][5] = "Yes", "maybe"
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        csv.writer(file).writerows(lines)
    with pytest.raises(ValueError, match="maybe"):
        grade.counts(run_dir)


# ---------------------------------------------------------------- the freeze


SECTION = """# Plan

## E3: evidence

**Status:** frozen 2027-02-01.

assistant.yaml: {digest}

### Amendments

(none)
"""
PROMPT = f"{gates.E3_PROMPTS_REL}/choose.v1.md"


def small_config() -> dict[str, Any]:
    config = copy.deepcopy(CONFIG)
    config["cases"] = config["cases"][:2]
    return config


def case_files(**changed: Any) -> dict[str, str]:
    return {
        f"{gates.E3_CASES_REL}/{c['id']}/case.yaml": yaml.safe_dump(
            {k: c[k] for k in ("id", "group", "fix")} | changed
        )
        for c in small_config()["cases"]
    }


def product() -> dict[str, str]:
    files = {rel: "x\n" for rel in gates.E3_CODE if Path(rel).suffix or rel.endswith("Dockerfile")}
    files |= {f"{rel}/file.txt": "x\n" for rel in gates.E3_CODE if f"{rel}" not in files}
    return {
        **files,
        PROMPT: "Pick one.\n",
        "kb/k8s/a.yaml": "id: a\n",
        gates.E3_CONFIG_REL: yaml.safe_dump(small_config()),
        ".gitignore": "results/\n",
    }


def frozen(commit: Any, *, cases_first: bool = True, digest: str | None = None, **case: Any) -> Path:
    """A repository frozen as PREREG E3.13 says, or with one thing wrong."""
    repo: Path = commit(product(), "product")
    commit.git("tag", CONFIG["kb_tag"])
    if cases_first:
        commit(case_files(**case), "cases")
    _, sha = freeze.write(repo)
    late = {} if cases_first else case_files(**case)
    commit({gates.PREREG_REL: SECTION.format(digest=digest or sha), **late}, "freeze")
    return repo


def failed(repo: Path, **kw: Any) -> set[str]:
    results = gates.run_gates(repo, "E3", mutating=False, **kw)
    return {g.name for g in results if not g.passed}


def test_a_repository_frozen_in_the_right_order_passes(git_repo: Any) -> None:
    repo = frozen(git_repo)
    assert freeze.problems(repo) == []
    assert failed(repo, run_id="e3-2027-02-02") == set()


def test_cases_committed_with_or_after_the_freeze_are_refused(git_repo: Any) -> None:
    assert failed(frozen(git_repo, cases_first=False)) == {"freeze_order"}


def test_no_cases_at_all(git_repo: Any) -> None:
    repo = git_repo(product(), "product")
    git_repo.git("tag", CONFIG["kb_tag"])
    assert any("cases come first" in p for p in freeze.problems(repo))
    _, sha = freeze.write(repo)
    git_repo({gates.PREREG_REL: SECTION.format(digest=sha)}, "freeze")
    assert failed(repo) == {"freeze_order"}


def test_a_case_that_says_something_else_than_the_config(git_repo: Any) -> None:
    repo = frozen(git_repo, fix=False)
    (order,) = (g for g in gates.run_gates(repo, "E3", mutating=False) if g.name == "freeze_order")
    assert not order.passed
    assert "fix is False" in order.detail


def test_a_case_whose_reference_runs_are_not_proven(git_repo: Any) -> None:
    repo = frozen(git_repo, reference_runs=["ref-c01-right-1"])
    (order,) = (g for g in gates.run_gates(repo, "E3", mutating=False) if g.name == "freeze_order")
    assert not order.passed
    assert "ref-c01-right-1" in order.detail


def test_a_wrong_hash_in_the_section(git_repo: Any) -> None:
    assert failed(frozen(git_repo, digest="0" * 64)) == {"frozen_assistant"}


def test_a_prompt_that_changed_between_the_hash_and_the_freeze(git_repo: Any) -> None:
    repo = git_repo(product(), "product")
    git_repo.git("tag", CONFIG["kb_tag"])
    git_repo(case_files(), "cases")
    _, sha = freeze.write(repo)
    git_repo({gates.PREREG_REL: SECTION.format(digest=sha), PROMPT: "Pick the best one.\n"}, "freeze")
    (gate,) = (g for g in gates.run_gates(repo, "E3", mutating=False) if g.name == "frozen_assistant")
    assert not gate.passed
    assert gate.data["different"] == ["code: core/kubepulse", "prompts: choose.v1.md"]


@pytest.mark.parametrize("rel", [PROMPT, f"{gates.E3_CASES_REL}/c01/case.yaml", "scenarios/lib/file.txt"])
def test_a_change_after_the_freeze_needs_an_amendment(git_repo: Any, rel: str) -> None:
    repo = frozen(git_repo)
    git_repo({rel: "id: other\n"}, "a change")
    assert failed(repo) == {"frozen_paths"}


def test_a_changed_knowledge_base(git_repo: Any) -> None:
    repo = frozen(git_repo)
    git_repo({"kb/k8s/a.yaml": "id: b\n"}, "kb")
    assert failed(repo) == {"kb_tag"}


def test_a_draft_section_refuses_everything_that_depends_on_it(git_repo: Any) -> None:
    repo = frozen(git_repo)
    text = (
        (repo / gates.PREREG_REL)
        .read_text(encoding="utf-8")
        .replace("frozen 2027-02-01.", "DRAFT, not frozen.")
    )
    git_repo({gates.PREREG_REL: text}, "back to draft")
    assert {"prereg_committed", "freeze_order", "frozen_assistant", "evaluation_runs"} <= failed(repo)


def test_development_runs_and_runs_from_before_the_freeze(git_repo: Any) -> None:
    repo = frozen(git_repo)
    before = git_repo.git("rev-parse", "HEAD~1")
    assert failed(repo, run_id="dev-1") == {"evaluation_runs"}
    assert failed(repo, run_id=CONFIG["development"]["runs"][0]) == {"evaluation_runs"}
    manifest = repo / gates.E3_RUNS_REL / "e3-1" / "manifest.json"
    put(manifest, {"git_sha": git_repo.git("rev-parse", "HEAD")})
    assert failed(repo) == set()
    assert failed(repo, run_id="e3-1") == set()  # the same run goes on
    assert failed(repo, run_id="e3-2") == {"evaluation_runs"}  # there is no second one
    put(manifest, {"git_sha": before})
    assert failed(repo) == {"evaluation_runs"}
