"""Discovery, informers and the cluster cache, against the fake API server.

Includes the two security tests the security-privacy skill requires for informers:
- Secrets (and every other never-collected resource) are never requested;
- objects are reduced on ingest (env literals, ConfigMap data, managedFields, last-applied).

And the snapshot parity test: the same recorded objects through `testbed/snapshot.py` (fake
kubectl) + `load_snapshot`, and through the fake API server + informers + `build_snapshot`, give
the same snapshot id, objects and meta (apart from `source` and `collected_at`).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from kubepulse.service.cache import ClusterCache
from kubepulse.service.discovery import ApiResource, discover, discover_all, is_watchable
from kubepulse.service.informer import GoneError, Informer, classify
from kubepulse.service.kube import ForbiddenPathError, KubeApiError, check_path
from kubepulse.snapshot.formats import REDACTED, is_excluded_resource
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.reduce import flatten
from kubepulse.snapshot.writer import build_payload

from conftest import CANARIES, DATA_DIR, REPO_ROOT, assert_no_canaries, sample_raw_objects
from kubefake import KUBEPULSE_CRDS, LISTWATCH, FakeKubeClient, Running, wait_for

CONTEXT = "kind-kubepulse-calico-rr"


def keyable(objects: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Flatten Lists and keep only objects a server could hold (kind, apiVersion and name)."""
    out = []
    for obj in flatten(objects):
        if (
            isinstance(obj, Mapping)
            and obj.get("kind")
            and obj.get("apiVersion")
            and (obj.get("metadata") or {}).get("name")
        ):
            out.append(dict(obj))
    return out


# ---------------------------------------------------------------- discovery


def test_check_path_refuses_secrets_in_any_group() -> None:
    for path in (
        "/api/v1/secrets",
        "/api/v1/namespaces/x/secrets/y",
        "/apis/example.dev/v1/secrets",
        "/api/v1/SECRETS?x=1",
    ):
        with pytest.raises(ForbiddenPathError):
            check_path(path)
    check_path("/api/v1/configmaps")
    check_path("/apis/coordination.k8s.io/v1/namespaces/kubepulse-agent/leases")


def test_discovery_excludes_never_collected_and_subresources() -> None:
    fake = FakeKubeClient(
        extra_resources=[ApiResource("", "v1", "pods", "Pod", True, LISTWATCH), *KUBEPULSE_CRDS]
    )
    names = {r.name for r in discover(fake).resources}
    assert "pods" in names
    assert "upgradeassessments.kubepulse.example.io" in names
    for never in (
        "secrets",
        "secrets.example.dev",
        "events",
        "events.events.k8s.io",
        "endpoints",
        "leases.coordination.k8s.io",
        "endpointslices.discovery.k8s.io",
        "controllerrevisions.apps",
        "componentstatuses",
        "pods.metrics.k8s.io",
        "things.custom.metrics.k8s.io",
        "pods/log",
    ):
        assert never not in names
    # Metrics groups are never even asked for their resource lists.
    assert not [p for p in fake.paths() if "metrics.k8s.io" in p]
    # Config exclusions apply on top.
    assert "pods" not in {r.name for r in discover(fake, ["pods"]).resources}


def test_discovery_prefers_the_preferred_version_and_reports_partial_failure() -> None:
    fake = FakeKubeClient(
        extra_resources=[
            ApiResource("example.dev", "v1", "widgets", "Widget", True, LISTWATCH),
            ApiResource("example.dev", "v1beta1", "widgets", "Widget", True, LISTWATCH),
        ]
    )
    widgets = [r for r in discover_all(fake).resources if r.plural == "widgets"]
    assert len(widgets) == 1
    assert widgets[0].version == "v1"
    fake.fail_next("GET", "/apis/example.dev/v1", KubeApiError(503, "ServiceUnavailable"))
    result = discover(fake)
    assert result.warnings == ["api-resources: partial discovery (some API groups were unavailable)"]


def test_is_watchable_needs_list_and_watch() -> None:
    assert not is_watchable(ApiResource("", "v1", "bindings", "Binding", True, frozenset({"create"})))
    assert is_watchable(ApiResource("", "v1", "pods", "Pod", True, LISTWATCH))


# ---------------------------------------------------------------- informers


def test_secrets_are_never_requested_and_objects_are_reduced_on_ingest(tmp_path: Path) -> None:
    objects = keyable(sample_raw_objects())
    fake = FakeKubeClient(objects, stamp=False)
    with Running(fake) as running:
        requested = {r.name for r in running.factory.requested}
        assert not [r for r in requested if is_excluded_resource(r)]
        assert "secrets" not in {r.plural for r in running.factory.requested}
        assert not [p for p in fake.paths() if "/secrets" in p]
        cached = [o for r in running.cache.resources() for o in running.cache.list_objects(r.name)]
        text = json.dumps(cached)
        for canary in CANARIES:
            assert canary not in text
        pod = running.cache.get("pods", "/Pod/shop/web-1")
        assert pod is not None
        assert pod["spec"]["containers"][0]["env"][0]["value"] == REDACTED
        private = running.cache.get("configmaps", "/ConfigMap/shop/app-settings")
        assert private is not None
        assert "data" not in private
        assert private["kubepulseRedactedKeys"] == ["a.json", "b.properties", "blob.bin"]
        # The cache's snapshot equals the writer's reduction of the same input.
        snapshot = running.cache.build_snapshot(context=CONTEXT)
        assert list(snapshot.objects) == build_payload(sample_raw_objects()).objects
        written = running.cache.write_snapshot(tmp_path, name="snap", context=CONTEXT)
        assert written.id == snapshot.id
        assert_no_canaries(tmp_path / "snap")


def test_list_pages_watch_updates_and_deletes() -> None:
    pods = [
        {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": f"p{i}", "namespace": "ns"}, "spec": {}}
        for i in range(5)
    ]
    fake = FakeKubeClient(pods, page_size_cap=2)
    with Running(fake) as running:
        assert len(running.cache.list_objects("pods")) == 5
        assert any(q.get("continue") for m, p, q in fake.requests if p == "/api/v1/pods")
        events: list[str] = []
        running.cache.add_listener(lambda e: events.append(f"{e.type}:{e.key}"))
        changed = {
            **pods[0],
            "spec": {"containers": [{"name": "c", "env": [{"name": "K", "value": "secret"}]}]},
        }
        fake.update(changed)
        wait_for(lambda: "MODIFIED:/Pod/ns/p0" in events)
        cached = running.cache.get("pods", "/Pod/ns/p0")
        assert cached is not None
        assert cached["spec"]["containers"][0]["env"][0]["value"] == REDACTED
        fake.update(pods[1], event_type="DELETED")
        wait_for(lambda: running.cache.get("pods", "/Pod/ns/p1") is None)
        fake.add(
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "p9", "namespace": "ns"}}, event=True
        )
        wait_for(lambda: running.cache.get("pods", "/Pod/ns/p9") is not None)
        # Watches always ask for bookmarks and carry a resourceVersion and a server-side timeout.
        watches = [q for m, p, q in fake.requests if m == "WATCH" and p == "/api/v1/pods"]
        assert watches
        assert all(q["resourceVersion"] and q["timeoutSeconds"] for q in watches)


def test_forbidden_resource_is_a_warning_and_does_not_block_sync() -> None:
    peer = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {"name": "rr"},
        "spec": {},
    }
    fake = FakeKubeClient([peer], forbidden=["bgppeers.crd.projectcalico.org"])
    with Running(fake) as running:
        snapshot = running.cache.build_snapshot()
        assert "bgppeers.crd.projectcalico.org: forbidden" in snapshot.meta.warnings
        assert "bgppeers.crd.projectcalico.org" not in snapshot.meta.resource_counts


def test_gone_relists() -> None:
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "p", "namespace": "ns"}}
    fake = FakeKubeClient([pod])
    with Running(fake) as running:
        lists_before = sum(1 for m, p, _ in fake.requests if m == "GET" and p == "/api/v1/pods")
        fake.emit(
            running.factory.informers["pods"].resource,
            {"type": "ERROR", "object": {"kind": "Status", "code": 410, "reason": "Expired"}},
        )
        wait_for(
            lambda: sum(1 for m, p, _ in fake.requests if m == "GET" and p == "/api/v1/pods") > lists_before
        )


class StubWatchClient:
    """Answers one list and one watch with a scripted event sequence."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.watch_queries: list[dict[str, str]] = []

    def request(self, method: str, path: str, **_: Any) -> Any:
        return {"metadata": {"resourceVersion": "10"}, "items": []}

    def watch(self, path: str, *, query: Mapping[str, str], timeout: float) -> Any:
        self.watch_queries.append(dict(query))
        events = self.events

        class Stream:
            def __iter__(self) -> Iterator[dict[str, Any]]:
                yield from events

            def close(self) -> None:
                pass

        return Stream()


def test_bookmarks_advance_the_resource_version_and_error_410_is_gone() -> None:
    res = ApiResource("", "v1", "pods", "Pod", True, LISTWATCH)
    client = StubWatchClient(
        [{"type": "BOOKMARK", "object": {"kind": "Pod", "metadata": {"resourceVersion": "42"}}}]
    )
    informer = Informer(client, res, ClusterCache())
    assert informer._watch("10") == "42"
    assert client.watch_queries[0]["resourceVersion"] == "10"
    gone = StubWatchClient([{"type": "ERROR", "object": {"code": 410}}])
    with pytest.raises(GoneError):
        Informer(gone, res, ClusterCache())._watch("10")


def test_classify_matches_the_testbed_words() -> None:
    assert classify(KubeApiError(403, "Forbidden")) == "forbidden"
    assert classify(KubeApiError(404, "NotFound")) == "not found"
    assert classify(KubeApiError(405, "MethodNotAllowed")) == "not listable"
    assert classify(KubeApiError(0, "unreachable (MaxRetryError)")) == "unreachable"
    assert classify(KubeApiError(500, "InternalError")) == "failed (HTTP 500)"


def test_nodefacts_come_from_nodefacts_objects() -> None:
    record = {
        "source": "agent",
        "collected_at": "2026-12-13T10:00:00Z",
        "kubelet": {
            "version": "v1.23.17",
            "config": None,
            "flags": ["--token-file=/etc/token", "--node-ip=10.0.0.5"],
        },
        "static_pods": None,
    }
    objects = [
        {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {"name": "w-1"},
            "status": {"nodeInfo": {"kubeletVersion": "v1.23.17"}},
        },
        {
            "apiVersion": "kubepulse.example.io/v1alpha1",
            "kind": "NodeFacts",
            "metadata": {"name": "w-1"},
            "status": record,
        },
        {"apiVersion": "kubepulse.example.io/v1alpha1", "kind": "NodeFacts", "metadata": {"name": "w-2"}},
    ]
    fake = FakeKubeClient(objects, extra_resources=KUBEPULSE_CRDS)
    with Running(fake) as running:
        snapshot = running.cache.build_snapshot()
    assert [f.node for f in snapshot.nodefacts] == ["w-1"]
    assert snapshot.nodefacts[0].kubelet.flags == ("--token-file=<redacted>", "--node-ip=10.0.0.5")
    assert "nodefacts: w-2: skipped (SnapshotError)" in snapshot.meta.warnings
    assert snapshot.meta.node_versions == {"w-1": "v1.23.17"}


def test_nodefacts_with_disagreeing_flag_files_are_dropped_and_reported_missing() -> None:
    # data-formats §2: a record whose kubelet.flag_files do not concatenate to kubelet.flags is
    # dropped with a warning, and a check that needs node facts then reports missing_facts for that
    # node instead of passing silently.
    from kubepulse.prechange.analyzer import analyze

    from conftest import make_entry

    record = {
        "source": "agent",
        "collected_at": "2026-12-25T10:00:00Z",
        "kubelet": {
            "version": "v1.34.13",
            "config": None,
            "flags": ["--pod-infra-container-image=registry.k8s.io/pause:3.10"],
            "flag_files": [
                {
                    "file": "/var/lib/kubelet/kubeadm-flags.env",
                    "var": "KUBELET_KUBEADM_ARGS",
                    "flags": ["--v=2"],
                }
            ],
        },
        "static_pods": None,
    }
    objects = [
        {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {"name": "w-1"},
            "status": {"nodeInfo": {"kubeletVersion": "v1.34.13"}},
        },
        {
            "apiVersion": "kubepulse.example.io/v1alpha1",
            "kind": "NodeFacts",
            "metadata": {"name": "w-1"},
            "status": record,
        },
    ]
    fake = FakeKubeClient(objects, extra_resources=KUBEPULSE_CRDS)
    with Running(fake) as running:
        snapshot = running.cache.build_snapshot()
    assert snapshot.nodefacts == ()
    assert "nodefacts: w-1: skipped (SnapshotFormatError)" in snapshot.meta.warnings

    entry = make_entry(
        "k8s-1.35-kubelet-test-flag-removed",
        "flag_removed",
        {"component": "kubelet", "flag": "--pod-infra-container-image"},
        version="1.35",
        message="{object} {value}",
    )
    result = analyze(snapshot, [entry], current="1.34", target="1.35", generated_at="2026-12-25T00:00:00Z")
    doc = result.to_dict()
    assert doc["findings"] == []
    errors = [(e["error"], e["detail"]) for e in doc["errors"]]
    assert errors == [("missing_facts", "no NodeFacts record for node w-1")]


def test_extra_config_exclusions_are_recorded_in_meta(tmp_path: Path) -> None:
    fake = FakeKubeClient([{"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "p", "namespace": "n"}}])
    with Running(fake, excluded=["pods"]) as running:
        assert not running.cache.has_resource("pods")
        snapshot = running.cache.build_snapshot(excluded_resources=["secrets", "pods"])
        assert snapshot.meta.excluded_resources[-1] == "pods"
        meta = running.cache.write_snapshot(tmp_path, name="s", excluded_resources=["secrets", "pods"]).meta
    assert meta["excluded_resources"][-1] == "pods"
    loaded = load_snapshot(tmp_path / "s")
    assert loaded.meta.excluded_resources == snapshot.meta.excluded_resources
    assert "nodes: not collected; node_versions is empty" in loaded.meta.warnings


# ---------------------------------------------------------------- parity with testbed/snapshot.py

KUBECTL = json.loads((DATA_DIR / "testbed" / "kubectl.json").read_text(encoding="utf-8"))
# What discovery says about each recorded resource (kubectl api-resources only prints names).
RECORDED_RESOURCES = {
    "apiservices.apiregistration.k8s.io": ("apiregistration.k8s.io", "v1", "APIService", False),
    "bgpfilters.crd.projectcalico.org": ("crd.projectcalico.org", "v1", "BGPFilter", False),
    "bgppeers.crd.projectcalico.org": ("crd.projectcalico.org", "v1", "BGPPeer", False),
    "configmaps": ("", "v1", "ConfigMap", True),
    "cronjobs.batch": ("batch", "v1", "CronJob", True),
    "daemonsets.apps": ("apps", "v1", "DaemonSet", True),
    "deployments.apps": ("apps", "v1", "Deployment", True),
    "namespaces": ("", "v1", "Namespace", False),
    "nodes": ("", "v1", "Node", False),
    "pods": ("", "v1", "Pod", True),
    "serviceaccounts": ("", "v1", "ServiceAccount", True),
}


def load_testbed_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "kubepulse_testbed_snapshot_parity", REPO_ROOT / "testbed" / "snapshot.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cache_snapshot_matches_testbed_snapshot(tmp_path: Path) -> None:
    tool = load_testbed_tool()

    def runner(argv: Sequence[str], timeout: float) -> Any:
        verb = argv[3]
        if verb == "version":
            return tool.CommandResult(0, json.dumps(KUBECTL["version"]), "")
        if verb == "api-resources":
            return tool.CommandResult(0, "\n".join(KUBECTL["api_resources"]) + "\n", "")
        resource = argv[4]
        if resource in KUBECTL["forbidden"]:
            return tool.CommandResult(1, "", f"Error from server (Forbidden): {resource} is forbidden")
        empty = {"apiVersion": "v1", "kind": "List", "items": []}
        return tool.CommandResult(0, json.dumps(KUBECTL["get"].get(resource, empty)), "")

    clock = "2026-12-13T10:00:00Z"
    tool.take_snapshot(tool.Options(context=CONTEXT, out=tmp_path / "testbed"), runner, clock=lambda: clock)
    via_kubectl = load_snapshot(tmp_path / "testbed")

    extra = [
        ApiResource(g, v, name.split(".")[0], kind, ns, LISTWATCH)
        for name, (g, v, kind, ns) in RECORDED_RESOURCES.items()
    ]
    recorded = keyable([KUBECTL["get"][r] for r in KUBECTL["get"]])
    fake = FakeKubeClient(
        recorded,
        server_version=KUBECTL["version"]["serverVersion"]["gitVersion"],
        extra_resources=extra,
        forbidden=KUBECTL["forbidden"],
        stamp=False,
    )
    with Running(fake) as running:
        via_cache = running.cache.build_snapshot(context=CONTEXT, collected_at=clock)
        running.cache.write_snapshot(tmp_path, name="cache", context=CONTEXT, collected_at=clock)
    reloaded = load_snapshot(tmp_path / "cache")

    assert via_cache.id == via_kubectl.id
    assert via_cache.objects == via_kubectl.objects
    assert via_cache.nodefacts == via_kubectl.nodefacts
    for field in (
        "server_version",
        "node_versions",
        "context_sha256_12",
        "resource_counts",
        "excluded_resources",
        "redaction",
        "warnings",
        "collected_at",
        "format",
    ):
        assert getattr(via_cache.meta, field) == getattr(via_kubectl.meta, field), field
    assert (via_kubectl.meta.source, via_cache.meta.source) == ("kubectl", "informer")
    # Written and read back, the cache snapshot is unchanged.
    assert reloaded.id == via_cache.id
    assert reloaded.objects == via_cache.objects
    assert reloaded.meta == via_cache.meta


def test_agent_crs_stay_out_of_snapshot_objects_and_snapshot_files(tmp_path: Path) -> None:
    """NodeFacts and NodeReport statuses are not re-redacted on ingest, so they are never written to
    `objects.jsonl`: NodeFacts reach the snapshot through `nodefacts.jsonl` (flags redacted)."""
    canary_flag = "CANARY-nodefacts-flag-value-41c2"
    canary_report = "CANARY-nodereport-note-77d0"
    objects = [
        {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {"name": "w-1"},
            "status": {"nodeInfo": {"kubeletVersion": "v1.23.17"}},
        },
        {
            "apiVersion": "kubepulse.example.io/v1alpha1",
            "kind": "NodeFacts",
            "metadata": {"name": "w-1"},
            "status": {
                "source": "agent",
                "collected_at": "2026-12-13T10:00:00Z",
                "kubelet": {
                    "version": "v1.23.17",
                    "config": None,
                    "flags": [f"--oidc-client-secret={canary_flag}"],
                },
                "static_pods": None,
            },
        },
        {
            "apiVersion": "kubepulse.example.io/v1alpha1",
            "kind": "NodeReport",
            "metadata": {"name": "w-1"},
            "status": {"note": canary_report},
        },
    ]
    fake = FakeKubeClient(objects, extra_resources=KUBEPULSE_CRDS)
    with Running(fake) as running:
        snapshot = running.cache.build_snapshot()
        running.cache.write_snapshot(tmp_path, name="s")
    assert {o["kind"] for o in snapshot.objects} == {"Node"}
    assert [f.node for f in snapshot.nodefacts] == ["w-1"]
    assert snapshot.meta.resource_counts["nodefacts.kubepulse.example.io"] == 1
    text = "".join(p.read_text(encoding="utf-8") for p in sorted((tmp_path / "s").iterdir()))
    assert canary_flag not in text
    assert canary_report not in text
    assert "--oidc-client-secret=<redacted>" in text
