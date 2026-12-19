"""Performance budget: a 5,000-object snapshot loads and analyzes in under 5 s and 500 MB.

The time budget covers reading the snapshot directory (id verification included) and the analysis.
Memory is measured as the Python heap peak with tracemalloc, in a separate run so tracing does not
distort the timing. tracemalloc does not see interpreter and extension overhead, so it is a proxy
for RSS, not RSS itself; the margin to 500 MB is large.
"""

from __future__ import annotations

import time
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.writer import write_snapshot

from conftest import CONTROL_PLANE, MASTER, bgppeer, cp_node, k8s_node, kb_entry_dict, make_entry, workload

OBJECTS = 5000
TIME_BUDGET_S = 5.0
MEMORY_BUDGET_BYTES = 500 * 1024 * 1024


def cilium_and_metallb() -> list[dict[str, Any]]:
    """Node-selecting Cilium and MetalLB objects; odd ones select by the master label."""

    def selector(i: int) -> dict[str, Any]:
        return {"matchLabels": {MASTER if i % 2 else CONTROL_PLANE: ""}}

    objects: list[dict[str, Any]] = []
    for i in range(10):
        objects.append(
            {
                "apiVersion": "cilium.io/v2",
                "kind": "CiliumBGPClusterConfig",
                "metadata": {"name": f"bgp-{i}"},
                "spec": {"nodeSelector": selector(i), "bgpInstances": []},
            }
        )
        objects.append(
            {
                "apiVersion": "cilium.io/v2",
                "kind": "CiliumEgressGatewayPolicy",
                "metadata": {"name": f"egress-{i}"},
                "spec": {
                    "selectors": [{"podSelector": {}, "nodeSelector": {"matchLabels": {"zone": "z1"}}}],
                    "destinationCIDRs": ["0.0.0.0/0"],
                    "egressGateways": [{"nodeSelector": selector(i)}],
                },
            }
        )
        objects.append(
            {
                "apiVersion": "cilium.io/v2",
                "kind": "CiliumClusterwideNetworkPolicy",
                "metadata": {"name": f"host-{i}"},
                "spec": {"nodeSelector": selector(i), "ingress": []},
            }
        )
        for kind, version in (("L2Advertisement", "v1beta1"), ("BGPPeer", "v1beta2")):
            objects.append(
                {
                    "apiVersion": f"metallb.io/{version}",
                    "kind": kind,
                    "metadata": {"name": f"{kind.lower()}-{i}", "namespace": "metallb-system"},
                    "spec": {"nodeSelectors": [selector(i), {"matchLabels": {"zone": f"z{i % 3}"}}]},
                }
            )
    return objects


def synthetic_cluster(total: int = OBJECTS) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = [cp_node(f"cp-{i}") for i in range(3)]
    objects += [k8s_node(f"worker-{i:03d}", {"zone": f"z{i % 3}"}) for i in range(197)]
    objects += [
        bgppeer(f"peer-{i}", f"has({MASTER})" if i % 2 else f"has({CONTROL_PLANE})") for i in range(20)
    ]
    objects += cilium_and_metallb()
    ds_tolerations = [{"key": MASTER, "operator": "Exists", "effect": "NoSchedule"}]
    objects += [
        workload("DaemonSet", f"ds-{i}", {"tolerations": ds_tolerations}, namespace="kube-system")
        for i in range(40)
    ]
    # component_version: an old Calico; readiness: PDBs selecting every pod of a namespace with no
    # disruption allowed, and fail-closed webhooks backed by Services whose pods are not Ready.
    objects.append(
        workload(
            "DaemonSet",
            "calico-node",
            {"containers": [{"name": "calico-node", "image": "docker.io/calico/node:v3.20.0"}]},
            namespace="kube-system",
        )
    )
    # kube-proxy as a DaemonSet: `flags[]` and `value_regex` (both `--flag=value` and `--flag value` forms).
    objects.append(
        workload(
            "DaemonSet",
            "kube-proxy",
            {
                "containers": [
                    {
                        "name": "kube-proxy",
                        "image": "registry.k8s.io/kube-proxy:v1.23.17",
                        "command": ["/usr/local/bin/kube-proxy", "--cleanup-ipvs=true"],
                        "args": ["--proxy-mode", "userspace", "--masquerade-all"],
                    }
                ]
            },
            namespace="kube-system",
        )
    )
    objects += [
        {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": {"name": f"all-{n}", "namespace": f"ns-{n}"},
            "spec": {"selector": {}, "maxUnavailable": 0},
        }
        for n in range(20)
    ]
    objects += [
        {
            "apiVersion": "admissionregistration.k8s.io/v1",
            "kind": "ValidatingWebhookConfiguration",
            "metadata": {"name": f"guard-{n}"},
            "webhooks": [
                {
                    "name": f"pods-{n}.example.com",
                    "rules": [
                        {
                            "operations": ["CREATE"],
                            "apiGroups": [""],
                            "apiVersions": ["v1"],
                            "resources": ["pods"],
                        }
                    ],
                    "clientConfig": {"service": {"namespace": f"ns-{n}", "name": f"web-{n}"}},
                }
            ],
        }
        for n in range(10)
    ]
    i = 0
    while len(objects) < total:
        ns = f"ns-{i % 20}"
        spec = {"nodeSelector": {"zone": f"z{i % 3}"}} if i % 4 else {"nodeSelector": {MASTER: ""}}
        objects.append(workload("Deployment", f"web-{i}", spec, namespace=ns))
        objects.append(
            workload(
                "ReplicaSet", f"web-{i}-1", spec, namespace=ns, owner=("apps/v1", "Deployment", f"web-{i}")
            )
        )
        for p in range(4):
            pod = workload(
                "Pod",
                f"web-{i}-1-{p}",
                {**spec, "nodeName": f"worker-{(i + p) % 197:03d}"},
                namespace=ns,
                owner=("apps/v1", "ReplicaSet", f"web-{i}-1"),
            )
            pod["metadata"]["labels"] = {"app": f"web-{i}"}
            objects.append(pod)
        objects.append(
            {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "Ingress",
                "metadata": {
                    "name": f"web-{i}",
                    "namespace": ns,
                    "managedFields": [
                        {"manager": "kubectl", "operation": "Update", "apiVersion": "extensions/v1beta1"}
                    ],
                },
                "spec": {},
            }
        )
        objects.append(
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": f"web-{i}", "namespace": ns},
                "spec": {"selector": {"app": f"web-{i}"}},
            }
        )
        i += 1
    return objects[:total]


def applies_entry(entry_id: str, **conditions: Any) -> Any:
    """A `default_changed` entry on Services (the synthetic cluster has thousands), gated by `applies`."""
    raw = kb_entry_dict(
        entry_id,
        "default_changed",
        {"kinds": ["Service"], "path": "spec.sessionAffinity", "fires_when": "absent"},
    )
    raw["applies"].update(conditions)
    return KBEntry.from_dict(raw)


def entries() -> list[Any]:
    return [
        make_entry(
            "k8s-1.24-bench-label",
            "selector_depends_on_label",
            {"label_key": MASTER, "nodes_losing_label": MASTER},
        ),
        make_entry(
            "k8s-1.24-bench-taint",
            "toleration_missing_for_taint",
            {"taint": {"key": CONTROL_PLANE, "effect": "NoSchedule"}, "nodes_gaining_taint": CONTROL_PLANE},
        ),
        make_entry(
            "k8s-1.24-bench-api",
            "api_removed",
            {"group": "extensions", "version": "v1beta1", "kind": "Ingress"},
        ),
        make_entry(
            "k8s-1.24-bench-field",
            "default_changed",
            {"kinds": ["Service"], "path": "spec.ipFamilyPolicy", "fires_when": "absent"},
        ),
        make_entry(
            "k8s-1.24-bench-podspec",
            "default_changed",
            {
                "kinds": ["Pod", "Deployment", "ReplicaSet"],
                "path": "securityContext.seccompProfile",
                "path_mode": "pod_spec",
                "fires_when": "absent",
            },
        ),
        make_entry(
            "k8s-1.24-bench-narrowed-taint",
            "toleration_missing_for_taint",
            {
                "taint": {"key": CONTROL_PLANE, "effect": "NoSchedule"},
                "nodes_gaining_taint": CONTROL_PLANE,
                "nodes_with_taint": {"key": MASTER},
            },
        ),
        # Every node lacks NodeFacts here, so these report one missing_facts error per node.
        make_entry(
            "k8s-1.24-bench-flag", "flag_removed", {"component": "kubelet", "flag": "--network-plugin"}
        ),
        make_entry(
            "k8s-1.24-bench-static-flag",
            "flag_removed",
            {"component": "kube-apiserver", "flag": "--insecure-port"},
        ),
        make_entry(
            "k8s-1.24-bench-runtime",
            "node_requirement",
            {
                "source": "node_status",
                "field": "status.nodeInfo.kubeletVersion",
                "parse": "semver",
                "at_risk_when": {"operator": "semver_lt", "value": "1.24.0"},
            },
        ),
        make_entry(
            "k8s-1.24-bench-config",
            "config_value",
            {
                "object": {"kind": "ConfigMap", "name": "kube-proxy", "namespace": "kube-system"},
                "path": "data.config.conf|yaml.mode",
                "at_risk_when": {"operator": "eq", "value": "userspace"},
            },
        ),
        make_entry(
            "k8s-1.24-bench-flag-family",
            "flag_removed",
            {"component": "kube-proxy", "flags": ["--cleanup-ipvs", "--masquerade-all", "--absent"]},
        ),
        make_entry(
            "k8s-1.24-bench-flag-value",
            "flag_removed",
            {"component": "kube-proxy", "flag": "--proxy-mode", "value_regex": "^(userspace|kernelspace)$"},
        ),
        applies_entry(
            "k8s-1.24-bench-when-detected",
            when_detected={"kind": "DaemonSet", "namespace": "kube-system", "name": "kube-proxy"},
        ),
        applies_entry(
            "k8s-1.24-bench-unless-detected",
            unless_detected={"kind": "DaemonSet", "container": "calico-node", "image_regex": "calico/node"},
        ),
        make_entry("k8s-1.24-bench-manual", "manual", {}),
        make_entry(
            "addon-calico-bench",
            "component_version",
            {
                "component": "calico",
                "detect": {
                    "kind": "DaemonSet",
                    "name": "calico-node",
                    "container": "calico-node",
                    "image_regex": r"calico/node:v?(?P<version>\d+\.\d+\.\d+)",
                },
                "supported": [{"k8s": "1.24", "versions": ">=3.23, <3.30 || 3.30.*"}],
            },
            component="calico",
        ),
        make_entry("readiness-bench-pdb", "pdb_blocks_drain", {}, version=None, trigger="any_upgrade"),
        make_entry(
            "readiness-bench-webhook", "webhook_blocks_on_failure", {}, version=None, trigger="any_upgrade"
        ),
    ]


@pytest.fixture(scope="module")
def snapshot_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("bench")
    write_snapshot(out, synthetic_cluster(), source="kubectl", server_version="v1.23.17")
    return out


def _load_and_analyze(snapshot_dir: Path) -> Any:
    snapshot = load_snapshot(snapshot_dir)
    assert len(snapshot.objects) == OBJECTS
    return analyze(
        snapshot, entries(), target="1.24", include_readiness=True, generated_at="2026-12-12T00:00:00Z"
    )


@pytest.mark.benchmark
@pytest.mark.slow
def test_time_budget(snapshot_dir: Path) -> None:
    started = time.perf_counter()
    result = _load_and_analyze(snapshot_dir)
    elapsed = time.perf_counter() - started
    assert result.findings, "the synthetic cluster must exercise every check"
    assert {f.entry.id for f in result.findings} >= {
        "k8s-1.24-bench-label",
        "k8s-1.24-bench-taint",
        "k8s-1.24-bench-api",
        "k8s-1.24-bench-field",
        "k8s-1.24-bench-podspec",
        "k8s-1.24-bench-narrowed-taint",
        "addon-calico-bench",
        "readiness-bench-pdb",
        "readiness-bench-webhook",
        "k8s-1.24-bench-flag-family",
        "k8s-1.24-bench-flag-value",
        "k8s-1.24-bench-when-detected",
    }
    # flags[]: one finding per flag present (the third is absent); value_regex: `--proxy-mode userspace`.
    family = [f for f in result.findings if f.entry.id == "k8s-1.24-bench-flag-family"]
    assert sorted(str(f.evidence["flag"]) for f in family) == ["--cleanup-ipvs", "--masquerade-all"]
    [by_value] = [f for f in result.findings if f.entry.id == "k8s-1.24-bench-flag-value"]
    assert by_value.evidence["value"] == "userspace"
    # unless_detected matches calico-node, so that entry is out of the analysis.
    assert [kb_id for kb_id, _ in result.not_applicable] == ["k8s-1.24-bench-unless-detected"]
    assert "k8s-1.24-bench-unless-detected" not in result.applicable
    # Cilium and MetalLB adapters: odd objects select by the master label and lose it.
    label_kinds = {(f.ref.group, f.ref.kind) for f in result.findings if f.entry.id == "k8s-1.24-bench-label"}
    assert label_kinds >= {
        ("cilium.io", "CiliumBGPClusterConfig"),
        ("cilium.io", "CiliumEgressGatewayPolicy"),
        ("cilium.io", "CiliumClusterwideNetworkPolicy"),
        ("metallb.io", "L2Advertisement"),
        ("metallb.io", "BGPPeer"),
    }
    assert elapsed < TIME_BUDGET_S, f"{OBJECTS} objects took {elapsed:.2f}s (budget {TIME_BUDGET_S}s)"


@pytest.mark.benchmark
@pytest.mark.slow
def test_memory_budget(snapshot_dir: Path) -> None:
    tracemalloc.start()
    try:
        _load_and_analyze(snapshot_dir)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < MEMORY_BUDGET_BYTES, f"peak Python heap {peak / 2**20:.0f} MiB (budget 500 MiB)"
