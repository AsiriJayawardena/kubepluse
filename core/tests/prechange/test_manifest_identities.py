"""ADR-0008: manifest input keeps never-collected kinds (other than Secret) as identities only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse.prechange.inputs import load_analysis_input, load_manifests
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.reduce import identity_only, reduce_object, reduce_objects
from kubepulse.snapshot.writer import build_payload, write_snapshot

from conftest import REPO_ROOT, workload

SECRET_TEXT = "CANARY-manifest-identity-9a9a"  # noqa: S105 - a canary, not a credential


def event(api_version: str = "events.k8s.io/v1beta1") -> dict[str, Any]:
    return {
        "apiVersion": api_version,
        "kind": "Event",
        "metadata": {
            "name": "web-0.started",
            "namespace": "shop",
            "labels": {"team": SECRET_TEXT},
            "annotations": {"note": SECRET_TEXT},
        },
        "note": SECRET_TEXT,
        "regarding": {"kind": "Pod", "name": "web-0"},
    }


def endpointslice() -> dict[str, Any]:
    return {
        "apiVersion": "discovery.k8s.io/v1beta1",
        "kind": "EndpointSlice",
        "metadata": {"name": "web-abc", "namespace": "shop"},
        "addressType": "IPv4",
        "endpoints": [{"addresses": [SECRET_TEXT]}],
        "ports": [{"port": 80}],
    }


def secret(api_version: str = "v1") -> dict[str, Any]:
    return {
        "apiVersion": api_version,
        "kind": "Secret",
        "metadata": {"name": "db", "namespace": "shop"},
        "stringData": {"password": SECRET_TEXT},
    }


NEVER_COLLECTED = [
    event(),
    event("v1"),
    endpointslice(),
    {
        "apiVersion": "v1",
        "kind": "Endpoints",
        "metadata": {"name": "web", "namespace": "shop"},
        "subsets": [],
    },
    {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease", "metadata": {"name": "x", "namespace": "shop"}},
    {"apiVersion": "apps/v1", "kind": "ControllerRevision", "metadata": {"name": "r", "namespace": "shop"}},
    {"apiVersion": "v1", "kind": "ComponentStatus", "metadata": {"name": "etcd-0"}, "conditions": []},
    {
        "apiVersion": "metrics.k8s.io/v1beta1",
        "kind": "PodMetrics",
        "metadata": {"name": "p", "namespace": "shop"},
    },
]


class TestReduction:
    @pytest.mark.parametrize("obj", NEVER_COLLECTED, ids=lambda o: f"{o['apiVersion']}/{o['kind']}")
    def test_never_collected_kinds_become_identities(self, obj: dict[str, Any]) -> None:
        reduced = reduce_object(obj, manifest_identities=True)
        metadata: dict[str, Any] = {"name": obj["metadata"]["name"]}
        if "namespace" in obj["metadata"]:
            metadata["namespace"] = obj["metadata"]["namespace"]
        assert reduced == {"apiVersion": obj["apiVersion"], "kind": obj["kind"], "metadata": metadata}
        assert SECRET_TEXT not in json.dumps(reduced)

    @pytest.mark.parametrize("obj", NEVER_COLLECTED, ids=lambda o: f"{o['apiVersion']}/{o['kind']}")
    def test_without_the_flag_they_are_still_dropped(self, obj: dict[str, Any]) -> None:
        assert reduce_object(obj) is None

    @pytest.mark.parametrize("api_version", ["v1", "example.com/v1"])
    def test_secrets_are_dropped_even_from_manifests(self, api_version: str) -> None:
        assert reduce_object(secret(api_version), manifest_identities=True) is None

    def test_other_kinds_reduce_as_usual(self) -> None:
        deploy = workload(
            "Deployment", "web", {"containers": [{"name": "c", "env": [{"name": "A", "value": "x"}]}]}
        )
        assert reduce_object(deploy, manifest_identities=True) == reduce_object(deploy)

    def test_counts_and_idempotence(self) -> None:
        first = reduce_objects([event(), endpointslice(), secret()], manifest_identities=True)
        assert first.identities == 2
        assert first.dropped == {"/Secret": 1}
        again = reduce_objects(first.objects, manifest_identities=True)
        assert again.objects == first.objects
        assert again.identities == 2

    def test_identity_only(self) -> None:
        assert identity_only(event()) == {
            "apiVersion": "events.k8s.io/v1beta1",
            "kind": "Event",
            "metadata": {"name": "web-0.started", "namespace": "shop"},
        }


class TestLiveAndSnapshotPathsUnchanged:
    def test_build_payload_defaults_to_dropping(self) -> None:
        payload = build_payload([event(), endpointslice(), secret()])
        assert payload.objects == []
        assert payload.identities == 0

    def test_written_snapshots_drop_never_collected_kinds(self, tmp_path: Path) -> None:
        write_snapshot(tmp_path, [event(), endpointslice(), secret()], source="kubectl")
        snapshot = load_snapshot(tmp_path)
        assert snapshot.objects == ()
        assert "manifest_identities" not in snapshot.meta.redaction
        assert SECRET_TEXT not in (tmp_path / "objects.jsonl").read_text(encoding="utf-8")


def write_manifests(directory: Path, objects: list[dict[str, Any]]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "all.yaml").write_text(yaml.safe_dump_all(objects), encoding="utf-8")
    return directory


class TestManifestInput:
    def test_from_manifests_keeps_identities_and_flags_meta(self, tmp_path: Path) -> None:
        objects = [event(), endpointslice(), secret(), workload("Deployment", "web", {}, namespace="shop")]
        snapshot = load_manifests(write_manifests(tmp_path / "m", objects))
        kinds = sorted(f"{o['apiVersion']}/{o['kind']}" for o in snapshot.objects)
        assert kinds == [
            "apps/v1/Deployment",
            "discovery.k8s.io/v1beta1/EndpointSlice",
            "events.k8s.io/v1beta1/Event",
        ]
        assert snapshot.meta.redaction == {"manifest_identities": True}
        assert SECRET_TEXT not in json.dumps(list(snapshot.objects))
        assert snapshot.object_files["events.k8s.io/Event/shop/web-0.started"] == "all.yaml"

    def test_no_identities_no_flag(self, tmp_path: Path) -> None:
        snapshot = load_manifests(write_manifests(tmp_path / "m", [workload("Deployment", "web", {})]))
        assert snapshot.meta.redaction == {}

    def test_fixture_manifests_set_the_flag(self, tmp_path: Path) -> None:
        fixture = tmp_path / "fx"
        fixture.mkdir()
        (fixture / "meta.yaml").write_text(
            'current_version: "1.24"\ntarget_version: "1.25"\n', encoding="utf-8"
        )
        (fixture / "expect.yaml").write_text("findings: []\n", encoding="utf-8")
        (fixture / "objects.yaml").write_text(yaml.safe_dump_all([event("v1")]), encoding="utf-8")
        write_manifests(fixture / "manifests", [endpointslice(), secret()])
        snapshot = load_analysis_input(fixture).snapshot
        # objects.yaml is not manifest input: its Event is dropped; manifests/ keeps the identity.
        assert [o["kind"] for o in snapshot.objects] == ["EndpointSlice"]
        assert snapshot.meta.redaction.get("manifest_identities") is True

    @pytest.mark.parametrize(
        "entry_id",
        [
            "k8s-1.25-kube-apiserver-event-events-v1beta1-removed",
            "k8s-1.25-kube-apiserver-endpointslice-discovery-v1beta1-removed",
        ],
    )
    def test_repo_kb_fixtures_see_the_identity(self, entry_id: str) -> None:
        fixture = REPO_ROOT / "kb" / "fixtures" / entry_id / "positive"
        assert fixture.is_dir(), fixture
        snapshot = load_analysis_input(fixture).snapshot
        assert snapshot.meta.redaction.get("manifest_identities") is True
        for obj in snapshot.objects:
            if obj["kind"] in ("Event", "EndpointSlice"):
                assert set(obj) == {"apiVersion", "kind", "metadata"}
                assert set(obj["metadata"]) <= {"name", "namespace"}
