"""The UpgradeAssessment controller on the S1 objects, against the fake API server.

S1 (the Reddit Pi-Day shape): Calico route reflectors selected by `node-role.kubernetes.io/master`.
An UpgradeAssessment to 1.24 must produce the critical BGPPeer finding, persist it, write the CR
status (crds.md) and publish SSE events; re-runs dedupe, resolve and stay idempotent.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse.kb.loader import KnowledgeBase, load_kb
from kubepulse.service.assessments import AssessmentController, parse_spec, SpecError
from kubepulse.service.crds import RERUN_ANNOTATION
from kubepulse.service.snapshots import Snapshotter
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import FindingFilter, Store

from conftest import S1_ID, S1_POSITIVE, SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient, Running

UA_PATH = "/apis/kubepulse.example.io/v1alpha1/upgradeassessments"


def s1_objects() -> list[dict[str, Any]]:
    text = (S1_POSITIVE / "objects.yaml").read_text(encoding="utf-8")
    return [doc for doc in yaml.safe_load_all(text) if doc]


def ua(name: str, **spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "kubepulse.example.io/v1alpha1",
        "kind": "UpgradeAssessment",
        "metadata": {"name": name},
        "spec": {"targetVersion": "1.24", **spec},
    }


class Harness:
    def __init__(self, tmp_path: Path, objects: list[dict[str, Any]]) -> None:
        self.fake = FakeKubeClient(objects, extra_resources=KUBEPULSE_CRDS)
        self.running = Running(self.fake)
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        self.kb: KnowledgeBase = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.tmp = tmp_path

    def controller(self) -> AssessmentController:
        cache = self.running.cache
        return AssessmentController(
            cache=cache,
            store=self.store,
            kube=self.fake,
            kb=lambda: self.kb,
            snapshotter=Snapshotter(cache, self.store, self.tmp / "data", keep=3, context=None),
            publish=lambda t, d: self.events.append((t, dict(d))),
            not_synced_delay=0.01,
        )

    def status(self, name: str) -> dict[str, Any]:
        obj = self.fake.get_object("kubepulse.example.io", "upgradeassessments", name)
        assert obj is not None
        return dict(obj.get("status") or {})


async def until(predicate: Callable[[], bool], timeout: float = 20.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached in time")


def run_with_controller(h: Harness, scenario: Callable[[AssessmentController], Any]) -> None:
    async def main() -> None:
        controller = h.controller()
        task = asyncio.create_task(controller.run())
        try:
            await scenario(controller)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with h.running:
        asyncio.run(main())


def phase(h: Harness, name: str) -> str | None:
    row = h.store.get_assessment_row(name)
    return row["phase"] if row else None


def test_s1_assessment_reports_the_critical_bgppeer(tmp_path: Path) -> None:
    h = Harness(tmp_path, s1_objects())

    async def scenario(controller: AssessmentController) -> None:
        h.fake.request("POST", UA_PATH, body=ua("to-1-24"))  # as `kubectl create` would
        await until(lambda: phase(h, "to-1-24") == "Completed")

        findings = h.store.list_findings(FindingFilter(assessment_id="to-1-24"), limit=50).items
        bgp = [f for f in findings if f["object"]["kind"] == "BGPPeer"]
        assert len(bgp) == 1
        finding = bgp[0]
        assert finding["kb_id"] == S1_ID
        assert finding["severity"] == "critical"
        assert finding["object"] == {
            "apiVersion": "crd.projectcalico.org/v1",
            "kind": "BGPPeer",
            "namespace": None,
            "name": "peer-with-route-reflectors",
        }
        assert finding["field"] == "spec.peerSelector"
        assert finding["evidence"]["before"] == ["cp-1"] and finding["evidence"]["after"] == []
        assert finding["status"] == "open"

        await until(lambda: h.status("to-1-24").get("phase") == "Completed")
        status = h.status("to-1-24")
        assert status["observedGeneration"] == 1
        assert status["currentVersion"] == "1.23"
        assert status["kbVersion"] == h.kb.version
        assert len(status["snapshotId"]) == 16
        assert status["summary"]["critical"] >= 1
        assert {"id": finding["id"], "kbId": S1_ID, "severity": "critical",
                "object": "BGPPeer/peer-with-route-reflectors"} in status["topFindings"]
        ready = status["conditions"][0]
        assert (ready["type"], ready["status"], ready["reason"]) == ("Ready", "True", "AnalysisComplete")

        types = [t for t, _ in h.events]
        assert types[0] == "assessment.updated" and h.events[0][1]["phase"] == "Running"
        assert ("finding.created", finding["id"]) in [(t, d.get("id")) for t, d in h.events]
        assert h.events[-1][0] == "assessment.updated" and h.events[-1][1]["phase"] == "Completed"
        # The snapshot used for the run is recorded and kept on disk.
        assert h.store.get_snapshot(status["snapshotId"]) is not None

        # Our own status writes come back as watch events but start nothing new.
        patches = len(h.fake.patches)
        await asyncio.sleep(0.3)
        assert await controller.reconcile("to-1-24") == "noop"
        assert len(h.fake.patches) == patches

    run_with_controller(h, scenario)


def test_rerun_annotation_and_resolution(tmp_path: Path) -> None:
    h = Harness(tmp_path, s1_objects())

    async def scenario(controller: AssessmentController) -> None:
        created = h.fake.request("POST", UA_PATH, body=ua("to-1-24"))
        await until(lambda: phase(h, "to-1-24") == "Completed")
        first = h.store.get_assessment_row("to-1-24")
        assert first is not None and first["runs"] == 1
        bgp_id = next(f for f in first["finding_ids"])

        # Fix the cluster: select route reflectors by the control-plane label instead.
        for group, version in (("crd.projectcalico.org", "v1"), ("projectcalico.org", "v3")):
            peer = h.fake.get_object(group, "bgppeers", "peer-with-route-reflectors")
            assert peer is not None
            peer["spec"]["peerSelector"] = "has(node-role.kubernetes.io/control-plane)"
            h.fake.update(peer)
        cp = h.fake.get_object("", "nodes", "cp-1")
        assert cp is not None
        h.fake.update(cp)
        await asyncio.sleep(0.2)

        h.events.clear()
        annotated = copy.deepcopy(h.fake.get_object("kubepulse.example.io", "upgradeassessments", "to-1-24"))
        assert annotated is not None and created["metadata"]["uid"] == annotated["metadata"]["uid"]
        annotated["metadata"]["annotations"] = {RERUN_ANNOTATION: "2026-12-13T12:00:00Z"}
        h.fake.update(annotated)
        await until(lambda: (h.store.get_assessment_row("to-1-24") or {}).get("runs") == 2)
        await until(lambda: phase(h, "to-1-24") == "Completed")
        resolved = h.store.get_finding(bgp_id)
        assert resolved is not None and resolved["status"] == "resolved"
        assert ("finding.resolved", bgp_id) in [(t, d.get("id")) for t, d in h.events]
        assert h.status("to-1-24")["summary"]["critical"] == 0

        # The same annotation value does not run it again.
        assert await controller.reconcile("to-1-24") == "noop"

    run_with_controller(h, scenario)


@pytest.mark.parametrize(
    ("spec", "reason"),
    [
        ({"kbRef": "git:main"}, "KBRefUnsupported"),
        ({"targetVersion": "1.22"}, "InvalidInput"),
        ({"targetVersion": "2.0"}, "InvalidSpec"),
        ({"scope": "namespaces"}, "InvalidSpec"),
    ],
)
def test_bad_specs_fail_with_a_reason(tmp_path: Path, spec: dict[str, Any], reason: str) -> None:
    h = Harness(tmp_path, s1_objects())

    async def scenario(controller: AssessmentController) -> None:
        h.fake.request("POST", UA_PATH, body=ua("bad", **spec))
        await until(lambda: h.status("bad").get("phase") == "Failed")
        condition = h.status("bad")["conditions"][0]
        assert (condition["status"], condition["reason"]) == ("False", reason)
        assert phase(h, "bad") == "Failed"
        assert h.events[-1] == ("assessment.updated", {"id": "bad", "phase": "Failed", "reason": reason})

    run_with_controller(h, scenario)


def test_namespace_scope_drops_other_namespaces(tmp_path: Path) -> None:
    pinned = {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "agent", "namespace": "shop"},
        "spec": {
            "selector": {"matchLabels": {"app": "agent"}},
            "template": {
                "metadata": {"labels": {"app": "agent"}},
                "spec": {
                    "nodeSelector": {"node-role.kubernetes.io/master": ""},
                    "tolerations": [{"operator": "Exists"}],
                    "containers": [{"name": "a", "image": "a:1"}],
                },
            },
        },
    }
    h = Harness(tmp_path, [*s1_objects(), pinned])

    def namespaces_of(assessment: str) -> set[str | None]:
        items = h.store.list_findings(FindingFilter(status=None, assessment_id=assessment), limit=50).items
        return {f["object"]["namespace"] for f in items}

    async def scenario(controller: AssessmentController) -> None:
        h.fake.request("POST", UA_PATH, body=ua("all"))
        await until(lambda: phase(h, "all") == "Completed")
        assert "shop" in namespaces_of("all")  # the DaemonSet pinned to master nodes

        h.fake.request("POST", UA_PATH, body=ua("ns", scope="namespaces", namespaces=["other"]))
        await until(lambda: phase(h, "ns") == "Completed")
        # Cluster-scoped objects stay in scope (the BGPPeer); namespace shop is out.
        assert namespaces_of("ns") == {None}

    run_with_controller(h, scenario)


def test_parse_spec_defaults() -> None:
    assert parse_spec({"targetVersion": "1.30"}) == {
        "target_version": "1.30",
        "scope": "cluster",
        "namespaces": [],
        "include_readiness": True,
    }
    assert parse_spec({"targetVersion": "1.30", "includeReadiness": False})["include_readiness"] is False
    with pytest.raises(SpecError):
        parse_spec({})
