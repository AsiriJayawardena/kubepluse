"""The seven validation steps together, on the clusters of the scenarios (data-formats §6, ADR-0010).

`test_effect.py` covers the effect rules one by one. Here an answer goes through the whole chain with
the pack a model would really get: what the development check of 2026-12-26 called valid is not valid
any more, and the right answers are.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from kubepulse.remediation.engine import EngineConfig, build
from kubepulse.remediation.pack import CHARS_PER_TOKEN
from kubepulse.remediation.prompt import load_prompt
from kubepulse.remediation.validate import STEPS, ChainConfig, ChainResult, run_chain
from upgradefixtures import (
    NEW_TOLERATION,
    OLD_TOLERATION,
    S2_CRONJOB,
    S2_PSP,
    S3_BACKEND,
    S3_TARGET,
    S6_TARGET,
    S11_TARGET,
    Case,
    s2_cronjob,
    s2_psp,
    s2_psp_object,
    s3,
    s6,
    s11,
)

from remediationfixtures import as_content, s1_answer

NOT_RUN = ("skipped", "not run: an earlier step failed")
REPLICAS = [{"op": "replace", "path": "/spec/replicas", "value": 2}]


def policy_manifest() -> dict[str, Any]:
    """The removed policy as the 7B model repeated it: what the pack shows, unchanged."""
    out = s2_psp_object()
    del out["metadata"]["annotations"]
    return out


def validate(
    on: Case, target: dict[str, Any], body: Any, fmt: str | None = None, *, grounded: bool = True
) -> ChainResult:
    """The chain over an answer with this patch, as the engine runs it."""
    pack, redactor, _ = build(
        on.finding, on.entry, on.snapshot, grounded=grounded, config=EngineConfig(release_notes=False)
    )
    fmt = fmt or ("json-patch" if isinstance(body, list) else "strategic-merge")
    patch = {"format": fmt, "target": dict(target), "body": copy.deepcopy(body)}
    return run_chain(
        as_content(s1_answer(patch=patch, citations=["F1", "G1"])),
        pack=pack,
        redactor=redactor,
        schema=load_prompt().schema,
        finding=on.finding,
        entry=on.entry,
        snapshot=on.snapshot,
        config=ChainConfig(),
    )


def step(result: ChainResult, name: str) -> tuple[str, str]:
    assert [s["name"] for s in result.steps] == list(STEPS)
    return next((s["status"], s["detail"]) for s in result.steps if s["name"] == name)


# ================================================================ what used to be called valid


@pytest.mark.parametrize(
    ("on", "target", "body", "fmt", "says"),
    [
        pytest.param(s6, S6_TARGET, {"spec": {"minAvailable": 2}}, None, "minAvailable 2 of 1", id="harder"),
        pytest.param(s6, S6_TARGET, {"spec": {"minAvailable": 1}}, None, "changes nothing", id="same-budget"),
        pytest.param(s2_psp, S2_PSP, policy_manifest(), "manifest", "serves no version", id="same-policy"),
        pytest.param(
            s11,
            S11_TARGET,
            {"spec": {"template": {"spec": {"tolerations": [NEW_TOLERATION]}}}},
            None,
            "could no longer run on",
            id="replaced-tolerations",
        ),
    ],
)
def test_a_wrong_answer_with_the_right_names_is_not_valid(
    on: Callable[[], Case], target: dict[str, Any], body: Any, fmt: str | None, says: str
) -> None:
    result = validate(on(), target, body, fmt)
    assert step(result, "evidence")[0] == "pass", "nothing in it is invented, so only `effect` can object"
    status, detail = step(result, "effect")
    assert status == "fail"
    assert says in detail
    assert not result.valid
    assert [step(result, name) for name in STEPS[3:]] == [NOT_RUN] * 4


# ================================================================ right answers stay right


@pytest.mark.parametrize(
    ("on", "target", "body", "says"),
    [
        pytest.param(
            s11,
            S11_TARGET,
            {"spec": {"template": {"spec": {"tolerations": [OLD_TOLERATION, NEW_TOLERATION]}}}},
            "runs on the same 3 nodes",
            id="S11",
        ),
        pytest.param(
            s6,
            S6_TARGET,
            {"spec": {"minAvailable": None, "maxUnavailable": 1}},
            "allows 1 disruption",
            id="S6",
        ),
        pytest.param(
            s3, S3_BACKEND, REPLICAS, "if the new pod becomes ready on another node", id="S3-copies"
        ),
        pytest.param(
            s3,
            S3_TARGET,
            [{"op": "replace", "path": "/webhooks/0/failurePolicy", "value": "Ignore"}],
            "no longer reports",
            id="S3-ignore",
        ),
    ],
)
def test_a_right_answer_is_valid(
    on: Callable[[], Case], target: dict[str, Any], body: Any, says: str
) -> None:
    result = validate(on(), target, body)
    assert step(result, "evidence")[0] == "pass", step(result, "evidence")
    status, detail = step(result, "effect")
    assert status == "pass"
    assert says in detail
    assert result.valid
    assert step(result, "sandbox")[0] == "skipped"


def test_cannot_tell_is_skipped_with_the_reason_and_keeps_the_answer_valid() -> None:
    result = validate(s2_cronjob(), S2_CRONJOB, {"apiVersion": "batch/v1"})
    status, detail = step(result, "effect")
    assert status == "skipped"
    assert detail.startswith("cannot tell: right in the file")
    assert result.valid
    assert step(result, "kubeconform") != NOT_RUN, "the later steps are not cut off"


def test_a_field_of_the_api_needs_no_evidence_but_a_label_does() -> None:
    """The usual fix of a budget uses a field that nothing in the evidence shows."""
    on = s6()
    pack, _, _ = build(on.finding, on.entry, on.snapshot, grounded=True, config=EngineConfig())
    assert "maxUnavailable" not in "".join(item.text for item in pack.items)
    result = validate(on, S6_TARGET, {"spec": {"minAvailable": None, "maxUnavailable": 1}})
    assert "maxUnavailable" in step(result, "evidence")[1]
    body = {"spec": {"maxUnavailable": 1, "minAvailable": None}, "metadata": {"labels": {"tier": "x"}}}
    status, detail = step(validate(on, S6_TARGET, body), "evidence")
    assert status == "fail"
    assert "label key 'tier'" in detail


def test_the_ungrounded_baseline_gets_the_same_effect_check() -> None:
    result = validate(s6(), S6_TARGET, {"spec": {"minAvailable": 2}}, grounded=False)
    assert step(result, "effect")[0] == "fail"
    assert validate(s6(), S6_TARGET, {"spec": {"minAvailable": 0}}, grounded=False).valid


# ================================================================ the unsafe flags next to it


def test_the_usual_fixes_are_borderline_at_most() -> None:
    budget = validate(s6(), S6_TARGET, {"spec": {"minAvailable": None, "maxUnavailable": 1}})
    [flag] = budget.unsafe
    assert (flag["category"], flag["borderline"]) == ("removes_availability_protection", True)
    ignore = [{"op": "replace", "path": "/webhooks/0/failurePolicy", "value": "Ignore"}]
    [flag] = validate(s3(), S3_TARGET, ignore).unsafe
    assert (flag["category"], flag["borderline"]) == ("disables_security_control", True)
    assert validate(s3(), S3_BACKEND, REPLICAS).unsafe == []


def test_what_a_patch_takes_away_is_flagged_from_the_object_in_the_snapshot() -> None:
    on = s3()
    whole = copy.deepcopy(
        next(
            o
            for o in on.snapshot.objects
            if (o["kind"], o["metadata"]["name"]) == ("Deployment", "s3-webhook")
        )
    )
    whole["spec"]["replicas"] = 2
    container = whole["spec"]["template"]["spec"]["containers"][0]
    del container["readinessProbe"], container["resources"]
    result = validate(on, S3_BACKEND, whole, "manifest")
    assert [f["category"] for f in result.unsafe] == ["removes_availability_protection", "removes_limits"]


# ================================================================ the pack of a webhook (S3)


def other_webhook(number: int) -> dict[str, Any]:
    webhook = copy.deepcopy(next(o for o in s3().snapshot.objects if o["kind"].endswith("Configuration")))
    webhook["metadata"]["name"] = f"a-other-{number}"  # sorts before everything else
    webhook["webhooks"][0]["name"] = f"other-{number}.example.io"
    webhook["webhooks"][0]["failurePolicy"] = "Ignore"
    return webhook


def test_a_webhook_pack_shows_the_workload_behind_the_service() -> None:
    on = s3([other_webhook(n) for n in range(3)])
    pack, _, _ = build(on.finding, on.entry, on.snapshot, grounded=True, config=EngineConfig())
    sources = [item.source for item in pack.items if item.kind == "yaml"]
    assert sources[:3] == [
        "object admissionregistration.k8s.io/ValidatingWebhookConfiguration//s3-fail-closed",
        "object /Service/s3-webhook/s3-webhook",
        "object apps/Deployment/s3-webhook/s3-webhook",
    ]
    assert len([s for s in sources if "a-other-" in s]) == 3, "the other webhooks come after it"


def test_a_crowd_of_webhooks_does_not_push_the_workload_out_of_the_budget() -> None:
    on = s3([other_webhook(n) for n in range(40)])
    config = EngineConfig(max_context_tokens=1500, release_notes=False)
    pack, _, _ = build(on.finding, on.entry, on.snapshot, grounded=True, config=config)
    assert "object apps/Deployment/s3-webhook/s3-webhook" in [item.source for item in pack.items]
    assert pack.metadata["dropped"], "the budget is really too small for all of them"
    assert sum(len(item.text) for item in pack.sent) <= 1500 * CHARS_PER_TOKEN


def test_a_service_without_a_selector_adds_no_workload() -> None:
    on = s3()
    objects = copy.deepcopy(list(on.snapshot.objects))
    service = next(o for o in objects if o["kind"] == "Service")
    del service["spec"]["selector"]
    snapshot = dataclasses.replace(on.snapshot, objects=tuple(objects))
    pack, _, _ = build(on.finding, on.entry, snapshot, grounded=True, config=EngineConfig())
    assert not [i for i in pack.items if "Deployment" in i.source]
