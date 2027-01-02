"""`kubepulse remediate` without its command line (data-formats §12): the case, the result and the record."""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from analysisfixtures import S14_CHANGE_ID, s14_answer, s14_world
from fixfixtures import Answers, World, allow_all, real_kb, s1, s7, s8, s14, s15
from kubepulse.fixes.command import (
    FORMAT,
    Calls,
    InputError,
    Options,
    StoredFinding,
    StoredIncident,
    finding_case,
    remediate,
    stored_incident,
)
from kubepulse.remediation.again import SECOND_TRIES
from kubepulse.remediation.provider import ProviderError
from kubepulse.snapshot.formats import canonical_json
from upgradefixtures import Case, s2_cronjob, s6

from conftest import REPO_ROOT, snapshot_of
from remediationfixtures import s1_answer, s1_patch


def harness() -> Any:
    """The test harness's own reader of fix files."""
    path = REPO_ROOT / "scenarios" / "lib" / "remediate_tool.py"
    spec = importlib.util.spec_from_file_location("remediate_tool_for_fixes", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stored(case: Case | World) -> StoredFinding | StoredIncident:
    if isinstance(case, World):
        return stored_incident({**case.incident, "changes": case.changes}, case.snapshot)
    return finding_case([case.finding], None, {case.entry.id: case.entry}, case.snapshot)


def run(
    case: Case | World, provider: Any = None, *, audit: Path | None = None, **options: Any
) -> dict[str, Any]:
    document = asyncio.run(remediate(stored(case), Options(**options), provider, Calls(audit)))
    json.dumps(document)  # it is written to a file
    return document


def answer(choice: str, *items: str) -> dict[str, Any]:
    return {"reason": "It undoes the change (I1).", "choice": choice, "citations": list(items or ["I1"])}


# ---------------------------------------------------------------- picking from the list


def test_the_rules_pick_without_a_model() -> None:
    document = run(s14(), by="rules")
    assert (document["format"], document["result"]) == (FORMAT, "fix")
    assert document["choice"]["by"] == "rules"
    assert document["calls"] == []
    assert document["pack"] is None
    settings = document["settings"]
    assert (settings["model"], settings["evidence"], settings["none"]) == (None, None, None)
    patch = document["fix"]["patch"]
    assert patch["target"]["kind"] == "Deployment"
    assert patch["body"][-1]["value"].endswith(":v1")


@pytest.mark.parametrize("make", [s14, s8, lambda: real_kb(s1()), s7, lambda: real_kb(s6())])
def test_the_harness_can_read_every_fix(make: Any) -> None:
    fix = run(make(), by="rules")["fix"]
    assert harness().check_fix(fix) == []


def test_a_model_picks_and_the_record_is_complete(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    listed = run(s14(), by="rules")["plan"]["candidates"]
    right = next(c["id"] for c in listed if c["rule_rank"] == 1)
    provider = Answers(answer(right))
    document = run(s14(), provider, audit=audit, seed=0)

    assert document["result"] == "fix"
    assert document["error"] is None
    assert document["choice"]["by"] == "model"
    assert document["choice"]["candidate_id"] == right
    assert [c["id"] for c in document["plan"]["candidates"]] == [c["id"] for c in listed]
    assert [i["id"] for i in document["pack"]["items"]][:1] == ["I1"]
    assert document["settings"]["model"] == "stand-in"
    assert "picked by model" in document["fix"]["source"]

    (call,) = document["calls"]
    assert call["prompt_version"] == "choose.v1"
    assert 500 < call["tokens_estimate"] <= 1500
    assert (call["tokens_in"], call["tokens_out"], call["latency_ms"]) == (900, 60, 1000)
    assert json.loads(call["response"])["choice"] == right
    (record,) = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert (record["id"], record["kind"]) == (call["id"], "fix_choice")
    assert record["prompt_sha256"] == call["prompt_sha256"]
    # The prompt is in the audit file and nowhere else.
    assert record["prompt_redacted"] not in json.dumps(document)


def test_none_of_them_is_a_result() -> None:
    document = run(s7(), Answers(answer("none")))
    assert document["result"] == "none"
    assert document["settings"]["none"] == "word"
    assert document["choice"]["candidate_id"] is None
    assert document["fix"] is None


@pytest.mark.parametrize(
    ("given", "error"),
    [
        (ProviderError("timeout", "no answer within 120 s"), "timeout"),
        (ProviderError("transport", "connection refused"), "unreachable"),
        ("I would restart it.", "bad answer"),
        ({"reason": "x", "choice": "A9", "citations": ["I1"]}, "bad answer"),
    ],
)
def test_without_a_usable_answer_the_rules_pick_and_the_record_says_so(given: Any, error: str) -> None:
    document = run(s14(), Answers(given))
    assert document["result"] == "no_answer"
    assert document["error"].startswith(error)
    assert document["choice"]["by"] == "rules"
    assert document["fix"] == run(s14(), by="rules")["fix"]
    assert len(document["calls"]) == 1


def test_nothing_to_offer_asks_nobody() -> None:
    provider = Answers()
    document = run(s15(), provider)
    assert document["result"] == "nothing_to_offer"
    assert provider.asked == []
    assert document["choice"] is None
    assert run(real_kb(s2_cronjob()), provider)["result"] == "nothing_to_offer"


def test_a_random_pick_can_be_repeated_and_takes_none_too() -> None:
    picks = [run(s7(), by="random", seed=seed) for seed in range(40)]
    assert {d["result"] for d in picks} == {"fix", "none"}
    actions = {d["fix"]["patch"]["body"][-1]["value"] for d in picks if d["fix"]}
    assert actions == {"128Mi", "256Mi", "512Mi"}
    again = run(s7(), by="random", seed=7)
    assert again["choice"] == picks[7]["choice"]
    assert again["choice"]["by"] == "random"


def test_the_seed_changes_the_order_of_the_list_and_nothing_else() -> None:
    policy = allow_all(s7().objects)
    first, second = (run(s7(), by="rules", seed=2, policy=policy) for _ in range(2))
    assert first["plan"] == second["plan"]
    assert first["plan"]["plan_hash"]
    orders = {
        tuple(c["title"] for c in run(s7(), by="rules", seed=n)["plan"]["candidates"]) for n in range(9)
    }
    assert len(orders) > 1
    fixes = {canonical_json(run(s7(), by="rules", seed=n)["fix"]["patch"]) for n in range(9)}
    assert len(fixes) == 1


def test_an_earlier_version_has_no_patch_but_says_what_to_undo() -> None:
    document = run(s8(), by="rules")
    assert document["fix"]["patch"] is None
    undo = document["fix"]["rollout_undo"]
    named = document["plan"]["candidates"][0]["previous_revision"]
    assert undo["replica_set"] == named["replica_set"]
    assert (undo["kind"], undo["name"], undo["to_revision"]) == ("Deployment", "s8-web", 1)


def test_dropped_changes_stay_only_when_asked() -> None:
    small = s7(memory="250Mi")
    usual = run(small, by="rules")["plan"]
    kept = run(small, by="rules", keep_dropped=True)["plan"]
    assert len(kept["candidates"]) > len(usual["candidates"])
    assert len(usual["dropped"]) >= len(kept["dropped"])


# ---------------------------------------------------------------- a patch the model writes


def test_a_written_suggestion_with_its_checks(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    document = run(s1(), Answers(s1_answer()), mode="text", audit=audit)
    assert document["result"] == "fix"
    assert (document["plan"], document["choice"], document["settings"]["by"]) == (None, None, None)
    assert document["suggestion"]["grounded"] is True
    assert document["validation"]["valid"] is True
    assert document["fix"]["patch"] == document["suggestion"]["patch"]
    assert harness().check_fix(document["fix"]) == []
    assert document["calls"][0]["prompt_version"] == "remediate.v1"
    record = json.loads(audit.read_text(encoding="utf-8"))
    assert record["suggestion_id"] == document["suggestion"]["id"] == document["validation"]["suggestion_id"]


def test_a_rejected_patch_still_goes_to_the_sandbox() -> None:
    # At the lowest level nothing names the new label, so the evidence step refuses a right answer.
    document = run(s1(), Answers(s1_answer(citations=["F1", "G1"])), mode="text", level="object")
    assert document["result"] == "rejected"
    failed = [s["name"] for s in document["validation"]["steps"] if s["status"] == "fail"]
    assert failed == ["evidence"]
    assert document["suggestion"]["grounded"] is False
    assert document["fix"]["patch"]["body"]


SAME = s1_answer(  # a check stops it: the selector already reads like this
    patch=s1_patch(
        [{"op": "replace", "path": "/spec/peerSelector", "value": "has(node-role.kubernetes.io/master)"}]
    )
)


@pytest.mark.parametrize("how", ["reason", "plain"])
def test_a_second_try_is_recorded_next_to_the_first(how: str, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    document = run(s1(), Answers(SAME, s1_answer()), mode="text", second_try=how, audit=audit)
    assert document["settings"]["second_try"] == how
    # The second answer counts.
    assert document["result"] == "fix"
    first, second = document["tries"]
    assert (first["counts"], second["counts"]) == (False, True)
    assert document["suggestion"] == second["suggestion"]
    assert document["validation"] == second["validation"]
    assert document["fix"]["patch"] == second["suggestion"]["patch"] == s1_answer()["patch"]
    assert first["suggestion"]["patch"] == SAME["patch"]
    assert [s["name"] for s in first["validation"]["steps"] if s["status"] == "fail"] == ["effect"]
    assert document["suggestion"]["tries"] == 2
    objection = document["suggestion"]["first_objection"]
    assert objection["step"] == "effect"
    assert objection["detail"].startswith("the patch changes nothing")
    # Both requests, in the output and in the audit file.
    assert [c["prompt_version"] for c in document["calls"]] == ["remediate.v1", "again.v1"]
    assert [c["prompt_sha256"] for c in document["calls"]] == [t["prompt_sha256"] for t in (first, second)]
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert [r["params"]["try"] for r in records] == [1, 2]
    assert {r["suggestion_id"] for r in records} == {document["suggestion"]["id"]}
    assert ("changes nothing" in records[1]["prompt_redacted"]) == (how == "reason")
    assert document["code_ms"] >= 0


def test_the_second_answer_is_the_result_even_when_it_is_worse() -> None:
    unsure = s1_answer(status="insufficient_context", patch=None, citations=[])
    refused = run(s1(), Answers(SAME, unsure), mode="text", second_try="reason")
    assert (refused["result"], refused["fix"]) == ("none", None)
    broken = run(s1(), Answers(SAME, "{}"), mode="text", second_try="reason")
    assert (broken["result"], broken["fix"], broken["suggestion"]) == ("rejected", None, None)
    assert broken["tries"][0]["suggestion"]["patch"] == SAME["patch"]


@pytest.mark.parametrize("second", ["not JSON", ProviderError("timeout", "too slow")])
def test_without_a_second_answer_the_first_one_stays(second: Any) -> None:
    document = run(s1(), Answers(SAME, second), mode="text", second_try="reason")
    assert document["result"] == "rejected"
    assert document["fix"]["patch"] == SAME["patch"]
    assert [t["counts"] for t in document["tries"]] == [True, False]
    assert document["suggestion"]["tries"] == 2
    assert len(document["calls"]) == 2
    assert document["error"] is None


def test_a_plain_call_is_one_request() -> None:
    provider = Answers(SAME, s1_answer())
    document = run(s1(), provider, mode="text")
    assert len(provider.asked) == len(document["tries"]) == 1
    assert document["settings"]["second_try"] == "off"
    assert document["suggestion"]["tries"] == 1
    assert document["suggestion"]["first_objection"] is None
    listed = run(s14(), by="rules")
    assert (listed["tries"], listed["settings"]["second_try"]) == (None, None)


def test_the_spec_has_every_setting_of_the_second_try() -> None:
    spec = (REPO_ROOT / "docs" / "specs" / "data-formats.md").read_text(encoding="utf-8")
    assert "**Second try** (optional, off by default" in spec
    assert all(f"| `{how}` |" in spec for how in SECOND_TRIES)


def test_a_second_try_is_for_written_patches_of_findings_only() -> None:
    with pytest.raises(InputError, match="a patch that a model writes for a finding"):
        run(s14(), Answers(), second_try="reason")
    with pytest.raises(InputError, match="a patch that a model writes for a finding"):
        analysis(*incident_file(), Answers(), second_try="reason")


def test_no_patch_and_no_answer_are_different() -> None:
    unsure = s1_answer(status="insufficient_context", patch=None, citations=[])
    assert run(s1(), Answers(unsure), mode="text")["result"] == "none"
    assert run(s1(), Answers("{}"), mode="text")["result"] == "rejected"
    late = run(s1(), Answers(ProviderError("timeout", "too slow")), mode="text")
    assert (late["result"], late["error"], late["fix"]) == ("no_answer", "timeout: too slow", None)


EVENT = {
    "id": "e_1",
    "ts": "2026-12-15T10:01:00Z",
    "type": "Warning",
    "reason": "Failed",
    "regarding": s14_world()["incident"].entity_key,
    "note": "the image cannot be pulled",
    "count": 3,
}


def incident_file(**more: Any) -> tuple[dict[str, Any], Any]:
    """The S14 incident as the API answers it, with the snapshot."""
    w = s14_world()
    changes = [{**w["change"].document(), "likely_trigger": True, "rollback": {"possible": True}}]
    document = {**w["incident"].to_dict(), "changes": changes, "timeline": [], "missing_changes": [], **more}
    return document, snapshot_of(list(w["objects"].values()), current="1.31")


def analysis(document: Mapping[str, Any], snapshot: Any, provider: Any, **options: Any) -> dict[str, Any]:
    case = stored_incident(document, snapshot)
    return asyncio.run(remediate(case, Options(mode="text", **options), provider, Calls()))


def test_a_written_analysis_of_an_incident() -> None:
    provider = Answers(s14_answer(S14_CHANGE_ID))
    document = analysis(*incident_file(events=[EVENT]), provider)
    assert document["result"] == "fix"
    assert document["analysis"]["incident_id"] == document["case"]["id"]
    action = next(a for a in document["analysis"]["actions"] if a["patch"])
    assert action["kind"] == "rollback"
    assert document["fix"]["patch"] == action["patch"]
    assert document["validation"] is None
    assert document["calls"][0]["prompt_version"] == "incident.v1"
    prompt = "\n".join(m["content"] for m in provider.asked[0][0])
    assert "likely_trigger" not in prompt  # what the API adds would tell the model what the rules think


def test_an_analysis_sees_events_only_when_the_file_has_them() -> None:
    files = (incident_file(), incident_file(events=[EVENT]))
    without, with_events = (analysis(*f, Answers(s14_answer(S14_CHANGE_ID))) for f in files)
    assert "events" not in [i["kind"] for i in without["pack"]["items"]]
    assert "E1" in [i["id"] for i in with_events["pack"]["items"]]
    # The answer cites E1, so it counts only when the model could read it.
    assert (without["result"], with_events["result"]) == ("rejected", "fix")
    assert "unknown_citation: E1" in without["error"]


# ---------------------------------------------------------------- the case


def test_a_finding_is_named_by_its_id_or_its_kb_id() -> None:
    first = s1().finding
    second = {**copy.deepcopy(first), "id": "f_2"}
    other = {**copy.deepcopy(first), "id": "f_3", "kb_id": "k8s-other"}
    entries = {str(first["kb_id"]): s1().entry, "k8s-other": s1().entry}

    def found(wanted: str | None, *findings: Mapping[str, Any]) -> Any:
        return finding_case(findings, wanted, entries, s1().snapshot).finding["id"]

    assert found(None, first) == first["id"]
    assert found("f_2", first, second) == "f_2"
    assert found("k8s-other", first, second, other) == "f_3"
    for wanted in (None, first["kb_id"]):
        with pytest.raises(InputError, match=r"more than one finding fits.*--finding(.|\n)*f_2"):
            found(wanted, first, second, other)
    with pytest.raises(InputError, match="no finding has the id 'f_9'"):
        found("f_9", first)
    with pytest.raises(InputError, match="no finding for this snapshot"):
        found(None)


def test_the_two_forms_of_an_incident_file_are_the_same() -> None:
    document, snapshot = incident_file()
    plain = stored_incident(document, snapshot)
    wrapped = stored_incident({"status": 200, "body": document}, snapshot)
    assert plain.describe() == wrapped.describe()
    assert plain.changes == wrapped.changes
    assert "likely_trigger" not in plain.changes[0]


@pytest.mark.parametrize(
    ("document", "why"),
    [
        ([], "holds no JSON object"),
        ({"status": 404, "body": {"title": "not found"}}, "holds no incident"),
        ({"items": []}, "holds no incident"),
    ],
)
def test_a_file_without_an_incident_is_refused(document: Any, why: str) -> None:
    with pytest.raises(InputError, match=why):
        stored_incident(document, s14().snapshot)


def test_an_incident_needs_its_own_cluster() -> None:
    document, _ = incident_file()
    with pytest.raises(InputError, match=r"does not hold apps/Deployment/.*while the incident is open"):
        stored_incident(document, s1().snapshot)
    with pytest.raises(InputError, match="`changes` is not a list"):
        stored_incident({**document, "changes": "none"}, s14().snapshot)
