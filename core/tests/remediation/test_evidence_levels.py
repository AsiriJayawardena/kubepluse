"""The three evidence levels of a free-text request (data-formats §6): what a model is told at each."""

from __future__ import annotations

import re
from typing import Any

import pytest

from analysisfixtures import S14_PROMPT_SHA256, s14_inputs
from fixfixtures import real_kb, s1
from kubepulse.remediation.engine import EngineConfig, build
from kubepulse.remediation.incident import AnalysisConfig, prepare
from kubepulse.remediation.pack import EVIDENCE_LEVELS, EvidenceLevel, GroundingPack
from kubepulse.remediation.prompt import load_prompt
from kubepulse.remediation.provider import Message, prompt_sha256
from upgradefixtures import Case, s2_cronjob, s3, s6, s11

from remediationfixtures import (
    S1_PROMPT_SHA256,
    S1_UNGROUNDED_PROMPT_SHA256,
    s1_entry,
    s1_finding,
    s1_snapshot,
)

CASES = {"S1": s1, "S2": s2_cronjob, "S3": s3, "S6": s6, "S11": s11}


def pack_at(
    case: Case, level: EvidenceLevel, *, grounded: bool = True
) -> tuple[GroundingPack, list[Message]]:
    config = EngineConfig(level=level)
    pack, _, messages = build(case.finding, case.entry, case.snapshot, grounded=grounded, config=config)
    return pack, messages


def text_of(messages: list[Message]) -> str:
    return "\n".join(m["content"] for m in messages)


def data_of(messages: list[Message]) -> str:
    """What the prompt says about this cluster, without the instructions."""
    return "\n".join(m["content"] for m in messages if m["role"] != "system")


@pytest.mark.parametrize("name", CASES)
def test_the_lowest_level_has_the_object_the_field_and_the_versions(name: str) -> None:
    case = real_kb(CASES[name]())
    pack, messages = pack_at(case, "object")
    assert [i.id for i in pack.items] == ["F1", "G1"]
    first = pack.items[0].text
    keys = set(re.findall(r"^(\w+):", first, flags=re.MULTILINE))
    assert keys <= {"object", "field", "applied_with", "current_version", "target_version"}
    assert "target_version" in keys
    # The id of the entry names the change: k8s-1.24-removed-master-label, for example.
    assert case.entry.id not in text_of(messages)
    assert case.finding["message"] not in text_of(messages)
    assert not pack.grounded


def test_the_lowest_level_does_not_name_the_answer() -> None:
    # The evidence of these two findings holds the answer: the new API version and the coming taint.
    cron, daemon = real_kb(s2_cronjob()), real_kb(s11())
    assert "replacement" in cron.finding["evidence"]
    assert "replacement" not in data_of(pack_at(cron, "object")[1])
    taint = "node-role.kubernetes.io/control-plane"
    assert taint in str(daemon.finding["evidence"])
    assert taint not in data_of(pack_at(daemon, "object")[1])


@pytest.mark.parametrize("level", ["object", "sources"])
def test_every_level_says_which_api_version_a_manifest_used(level: EvidenceLevel) -> None:
    # The cluster shows this object as batch/v1, whatever the manifest says.
    pack, _ = pack_at(real_kb(s2_cronjob()), level)
    assert "applied_with: batch/v1beta1" in pack.items[0].text
    assert "applied_with" not in pack_at(real_kb(s1()), level)[0].items[0].text


@pytest.mark.parametrize("name", CASES)
def test_the_middle_level_adds_what_was_looked_up_but_not_our_advice(name: str) -> None:
    case = real_kb(CASES[name]())
    pack, messages = pack_at(case, "sources")
    text = text_of(messages)
    assert case.entry.id not in text
    assert case.finding["message"] not in text
    quoted = next(i for i in pack.items if i.id == "K1")
    assert quoted.source == "quoted sources"
    assert re.findall(r"^(\w+):", quoted.text, flags=re.MULTILINE) == ["sources"]
    assert case.entry.sources[0].url in quoted.text
    full, _ = pack_at(case, "full")
    # The cluster objects and the release notes are the same as in the product's prompt.
    assert [i.source for i in pack.items if i.id[0] in "GR"] == [
        i.source for i in full.items if i.id[0] in "GR"
    ]
    assert case.entry.id in full.items[1].text


def test_full_is_the_products_prompt_and_ungrounded_is_the_lowest_level() -> None:
    case = Case(s1_snapshot(), s1_entry(), s1_finding())
    assert prompt_sha256(pack_at(case, "full")[1]) == S1_PROMPT_SHA256
    lowest = prompt_sha256(pack_at(case, "object")[1])
    assert lowest == S1_UNGROUNDED_PROMPT_SHA256
    assert prompt_sha256(pack_at(case, "full", grounded=False)[1]) == lowest
    assert {level: pack_at(case, level)[0].metadata["level"] for level in EVIDENCE_LEVELS} == {
        level: level for level in EVIDENCE_LEVELS
    }


def test_every_level_has_the_same_instructions() -> None:
    case = Case(s1_snapshot(), s1_entry(), s1_finding())
    systems = {pack_at(case, level)[1][0]["content"] for level in EVIDENCE_LEVELS}
    assert len(systems) == 1
    assert load_prompt().schema  # the same answer schema: it belongs to the prompt version


# ---------------------------------------------------------------- incidents


def analysis_at(level: EvidenceLevel, **overrides: Any) -> Any:
    return prepare(s14_inputs(**overrides), AnalysisConfig(level=level))


def test_an_incident_at_the_three_levels() -> None:
    full = analysis_at("full")
    assert full.prompt_sha256 == S14_PROMPT_SHA256
    incident = full.pack.items[0].text
    assert "likely_cause:" in incident

    sources = analysis_at("sources")
    first = sources.pack.items[0].text
    assert not re.search(r"^(likely_cause|cause|linked_changes):", first, flags=re.MULTILINE)
    assert re.search(r"^type:", first, flags=re.MULTILINE)  # what is wrong is still said
    assert [i.source for i in sources.pack.items] == [i.source for i in full.pack.items]

    lowest = analysis_at("object")
    assert [i.id for i in lowest.pack.items] == ["I1", "G1"]
    assert lowest.pack.items[0].text == first
    assert lowest.pack.items[1].source.startswith("object apps/Deployment/")
