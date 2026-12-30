"""Annotation values stay out of every question to a model, unless the finding is about that annotation
(data-formats §6, "Object texts"; §9, "Incident evidence pack")."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
import yaml

from incidentfixtures import deployment, record, ts
from kubepulse.fixer.privacy import RESTARTED_AT
from kubepulse.fixes.evidence import finding_evidence
from kubepulse.fixes.model import Plan
from kubepulse.incidents.model import Incident
from kubepulse.incidents.pack import build_incident_pack
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.redaction import Redactor
from kubepulse.remediation.effect import check_finding
from kubepulse.remediation.pack import build_pack, clean_object
from upgradefixtures import Case

from conftest import REPO_ROOT, snapshot_of

SECCOMP = "seccomp.security.alpha.kubernetes.io/pod"
KEPT = "runtime/default"
CANARY = "canary-9f3a-do-not-send"
ON_TEMPLATE = {"spec": {"template": {"metadata": {"annotations": {}}}}}


def shop() -> list[dict[str, Any]]:
    """A Deployment that sets the alpha seccomp annotation, and a Service in front of it. Both carry an
    annotation with a canary value, and the Service also carries the finding's key."""
    app = deployment("web", "shop")
    app["metadata"]["annotations"] = {"vendor.example/key": f"{CANARY}-object"}
    app["spec"]["template"]["metadata"]["annotations"] = {
        SECCOMP: KEPT,
        "vendor.example/key": f"{CANARY}-template",
        RESTARTED_AT: ts(0),
    }
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "annotations": {"vendor.example/key": f"{CANARY}-related", SECCOMP: f"{CANARY}-other-object"},
        },
        "spec": {"selector": app["spec"]["template"]["metadata"]["labels"], "ports": [{"port": 80}]},
    }
    return [app, service]


def seccomp_case() -> Case:
    name = "k8s-1.27-kubelet-seccomp-alpha-pod-annotation-removed-in-templates.yaml"
    path = next((REPO_ROOT / "kb").rglob(name))
    entry = KBEntry.from_dict(yaml.safe_load(path.read_text(encoding="utf-8")))
    snapshot = snapshot_of(shop(), current="1.26")
    found = analyze(snapshot, [entry], target="1.27").to_dict()["findings"]
    (finding,) = found
    return Case(snapshot, entry, finding)


def sent(level: str) -> str:
    case = seccomp_case()
    pack = build_pack(
        case.finding,
        case.entry,
        case.snapshot,
        grounded=level != "object",
        level=level,  # type: ignore[arg-type]
        redactor=Redactor(),
        max_context_tokens=6000,
        prompt_version="remediate.v1",
    )
    return "\n".join(item.text for item in [*pack.sent, *pack.items])


@pytest.mark.parametrize("level", ["object", "sources", "full"])
def test_the_grounding_pack_holds_only_the_value_the_finding_is_about(level: str) -> None:
    text = sent(level)
    assert CANARY not in text
    assert "vendor.example/key: <redacted>" in text
    assert KEPT in text
    assert ts(0) in text  # the restart time is no secret


def test_the_pick_from_the_list_keeps_the_value_the_finding_is_about() -> None:
    case = seccomp_case()
    evidence = finding_evidence(case.finding, case.entry, case.snapshot, Plan((), (), 0), Redactor())
    text = "\n".join(item.text for item in [*evidence.sent, *evidence.items])
    assert CANARY not in text
    assert KEPT in text


def test_the_annotations_of_a_cron_job_template_are_hidden_too() -> None:
    marks = {"annotations": {"vendor.example/key": CANARY}}
    cronjob = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "c", "namespace": "shop", **copy.deepcopy(marks)},
        "spec": {
            "jobTemplate": {
                "metadata": copy.deepcopy(marks),
                "spec": {"template": {"metadata": copy.deepcopy(marks), "spec": {"containers": []}}},
            }
        },
    }
    text = json.dumps(clean_object(cronjob))
    assert CANARY not in text
    assert text.count('"vendor.example/key": "<redacted>"') == 3


def test_the_incident_pack_holds_no_annotation_value() -> None:
    old, service = shop()
    new = copy.deepcopy(old)
    new["metadata"]["generation"] = 2
    new["spec"]["template"]["metadata"]["annotations"]["vendor.example/key"] = f"{CANARY}-changed"
    new["metadata"]["annotations"]["vendor.example/added"] = f"{CANARY}-added"
    change = record("update", old, new)
    key = "apps/Deployment/shop/web"
    incident = Incident.from_dict(
        {
            "id": "i_0000000000000001",
            "entity": {"kind": "workload", "key": key},
            "state": "open",
            "opened_at": ts(60),
            "type": "crash_loop",
            "severity": "high",
            "likely_cause": "",
            "cause": {"rule": "crash_loop", "change_id": change.id, "confidence": 0.8},
            "affected": {"pods": 1, "nodes": [], "pod_keys": [], "workloads": []},
            "triggers": [],
            "linked_changes": [change.id],
        }
    )
    snapshot = snapshot_of([new, service])
    pack = build_incident_pack(
        incident,
        redactor=Redactor(),
        max_context_tokens=6000,
        changes=[change],
        objects=snapshot.by_key,
    )
    text = "\n".join(item.text for item in [*pack.sent, *pack.items])
    assert {i.kind for i in pack.items} >= {"change", "yaml"}
    assert CANARY not in text
    assert KEPT not in text  # an incident is not about an annotation
    assert "vendor.example/added" in text


def patch(*ops: dict[str, Any]) -> dict[str, Any]:
    target = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
    return {"format": "json-patch", "target": target, "body": list(ops)}


def test_a_patch_that_repeats_the_stand_in_is_refused_and_one_by_key_is_not() -> None:
    case = seccomp_case()
    path = "/spec/template/metadata/annotations"
    by_key = patch({"op": "remove", "path": f"{path}/{SECCOMP.replace('/', '~1')}"})
    assert check_finding(case.finding, case.entry, case.snapshot, by_key).result != "fail"
    copied = patch({"op": "add", "path": f"{path}/vendor.example~1key", "value": "<redacted>"})
    found = check_finding(case.finding, case.entry, case.snapshot, copied)
    assert found.result == "fail"
    assert "hides the real value" in found.detail
