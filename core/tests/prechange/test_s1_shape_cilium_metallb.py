"""S1 (Reddit Pi-Day) rebuilt on Cilium BGP and MetalLB BGPPeer, against the real KB entry.

S1: BGP peering selected by `node-role.kubernetes.io/master`; kubeadm 1.24 removes that label from
control-plane nodes, the selection empties and peering collapses. The same shape must be critical on
Cilium (`CiliumBGPPeeringPolicy`, `CiliumBGPClusterConfig`) and MetalLB (`BGPPeer`). A selector that
still accepts the control-plane nodes after the rename must give no finding (regression must-pass).

A Kubernetes LabelSelector ANDs its requirements, so a single Cilium selector cannot say "master OR
control-plane". On Cilium the safe forms are a selector on the new key (kubeadm 1.20-1.23 nodes carry
both labels) or a requirement on the old key that the rename does not flip (`NotIn`). MetalLB ORs the
entries of `nodeSelectors`, so it can list both keys.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kubepulse.cli import main
from kubepulse.kb.model import KBEntry
from kubepulse.kb.yamlio import load_one
from kubepulse.prechange.analyzer import analyze
from kubepulse.snapshot.writer import write_snapshot

from conftest import (
    CONTROL_PLANE,
    MASTER,
    REPO_ROOT,
    S1_ID,
    SCHEMA_PATH,
    TEST_KB,
    cp_node,
    k8s_node,
    snapshot_of,
)

ENTRY_PATH = REPO_ROOT / "kb" / "k8s" / "1.24" / f"{S1_ID}.yaml"
T = "2026-12-12T00:00:00Z"


@pytest.fixture(scope="module")
def entry() -> KBEntry:
    return KBEntry.from_dict(load_one(ENTRY_PATH), ENTRY_PATH)


def cluster() -> list[dict[str, Any]]:
    return [cp_node("cp-1"), cp_node("cp-2"), cp_node("cp-3"), *(k8s_node(f"worker-{i}") for i in range(3))]


def cilium_peering_policy(node_selector: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "cilium.io/v2alpha1",
        "kind": "CiliumBGPPeeringPolicy",
        "metadata": {"name": "peer-with-route-reflectors"},
        "spec": {
            "nodeSelector": node_selector,
            "virtualRouters": [
                {
                    "localASN": 64512,
                    "exportPodCIDR": True,
                    "neighbors": [{"peerAddress": "10.0.0.1/32", "peerASN": 64512}],
                }
            ],
        },
    }


def cilium_cluster_config(node_selector: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "cilium.io/v2",
        "kind": "CiliumBGPClusterConfig",
        "metadata": {"name": "peer-with-route-reflectors"},
        "spec": {
            "nodeSelector": node_selector,
            "bgpInstances": [{"name": "rr", "localASN": 64512, "peers": []}],
        },
    }


def metallb_bgppeer(node_selectors: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "apiVersion": "metallb.io/v1beta2",
        "kind": "BGPPeer",
        "metadata": {"name": "peer-with-route-reflectors", "namespace": "metallb-system"},
        "spec": {
            "myASN": 64512,
            "peerASN": 64512,
            "peerAddress": "10.0.0.1",
            "nodeSelectors": node_selectors,
        },
    }


ON_MASTER = {"matchLabels": {MASTER: ""}}
ON_CONTROL_PLANE = {"matchLabels": {CONTROL_PLANE: ""}}

POSITIVE = {
    "cilium-peering-policy": cilium_peering_policy(ON_MASTER),
    "cilium-cluster-config": cilium_cluster_config(ON_MASTER),
    "cilium-cluster-config-expression": cilium_cluster_config(
        {"matchExpressions": [{"key": MASTER, "operator": "Exists"}]}
    ),
    "metallb-bgppeer": metallb_bgppeer([ON_MASTER]),
}

NEGATIVE = {
    "cilium-peering-policy-new-key": cilium_peering_policy(ON_CONTROL_PLANE),
    "cilium-cluster-config-new-key": cilium_cluster_config(
        {"matchExpressions": [{"key": CONTROL_PLANE, "operator": "Exists"}]}
    ),
    # References the old key, so it is in the label index and evaluated; the rename does not flip it.
    "cilium-cluster-config-old-key-notin": cilium_cluster_config(
        {
            "matchExpressions": [
                {"key": MASTER, "operator": "NotIn", "values": ["disabled"]},
                {"key": CONTROL_PLANE, "operator": "Exists"},
            ]
        }
    ),
    "metallb-bgppeer-old-or-new": metallb_bgppeer([ON_MASTER, ON_CONTROL_PLANE]),
}


@pytest.mark.parametrize("name", sorted(POSITIVE))
def test_s1_shape_is_critical(entry: KBEntry, name: str) -> None:
    obj = POSITIVE[name]
    result = analyze(snapshot_of([*cluster(), obj]), [entry], target="1.24", generated_at=T).to_dict()
    [finding] = result["findings"]
    assert finding["kb_id"] == S1_ID
    assert finding["severity"] == "critical"
    assert finding["object"]["kind"] == obj["kind"]
    assert finding["object"]["name"] == "peer-with-route-reflectors"
    assert finding["evidence"]["before"] == ["cp-1", "cp-2", "cp-3"]
    assert finding["evidence"]["after"] == []
    assert finding["evidence"]["criticality"] == "network-control-plane"
    assert result["errors"] == []


@pytest.mark.parametrize("name", sorted(NEGATIVE))
def test_selector_accepting_old_and_new_label_gives_no_finding(entry: KBEntry, name: str) -> None:
    result = analyze(snapshot_of([*cluster(), NEGATIVE[name]]), [entry], target="1.24", generated_at=T)
    doc = result.to_dict()
    assert doc["findings"] == []
    assert doc["errors"] == []


@pytest.mark.parametrize(
    ("name", "kind"),
    [("cilium-peering-policy", "CiliumBGPPeeringPolicy"), ("metallb-bgppeer", "BGPPeer")],
)
def test_cli_analyze_exits_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, kind: str
) -> None:
    snapshot = tmp_path / "snapshot"
    write_snapshot(snapshot, [*cluster(), POSITIVE[name]], source="kubectl", server_version="v1.23.17")
    argv = ["analyze", "--snapshot", str(snapshot), "--target", "1.24", "--kb", str(TEST_KB)]
    code = main([*argv, "--schema", str(SCHEMA_PATH), "--format", "json"])
    doc = json.loads(capsys.readouterr().out)
    assert code == 3
    assert [(f["kb_id"], f["object"]["kind"], f["severity"]) for f in doc["findings"]] == [
        (S1_ID, kind, "critical")
    ]
