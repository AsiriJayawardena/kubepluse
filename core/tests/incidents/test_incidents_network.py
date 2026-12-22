"""Network incidents: which probe dropped, and which change is the likely trigger (data-formats §9,
"Network causes"). Found by scenario S5 (CoreDNS misconfiguration).
"""

from __future__ import annotations

from typing import Any

import pytest

from incidentfixtures import at, node, node_state, ts
from kubepulse.incidents import DetectionRecord, Incident, IncidentEngine, Inputs, detection_from_dict
from kubepulse.incidents.links import ChangeView, dns_component, network_infrastructure, network_tier, view
from kubepulse.incidents.signals import detection_probes, probe_kind

NODES = ("worker-1", "worker-2", "worker-3")
COREDNS_CM = "/ConfigMap/kube-system/coredns"
SERVICE = "/Service/s8/s8-web"


def change(
    cid: str,
    obj: str,
    t: float,
    *,
    category: str,
    op: str = "update",
    fields: tuple[str, ...] = (),
    summary: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "id": cid,
        "ts": ts(t),
        "object": obj,
        "op": op,
        "category": category,
        "fields": list(fields),
        "summary": list(summary),
        "manager": "kubectl",
        "actor": "user",
    }


def probe_detection(entity: str, features: list[str], t: int = 60) -> DetectionRecord:
    return detection_from_dict(
        {
            "id": f"d_{entity}_{t}",
            "ts": ts(t),
            "detector": "rules",
            "mode": "baseline",
            "entity_kind": "node",
            "entity": entity,
            "risk": 0.8,
            "contributing_signals": [
                {"feature": f, "entity": entity, "delta": -0.9, "weight": 1 / len(features)} for f in features
            ],
            "explanation": f"{entity} probes dropped.",
            "rollout_id": None,
            "step_id": None,
        }
    )


def open_network(features: list[str], changes: list[dict[str, Any]]) -> Incident:
    engine = IncidentEngine()
    nodes = [node_state(node(n)) for n in NODES]
    detections = [probe_detection(n, features) for n in NODES]
    opened = [
        u.incident
        for t in (60, 75)
        for u in engine.evaluate(at(t), Inputs(nodes=nodes, detections=detections, changes=changes)).updates
        if u.kind == "opened"
    ]
    assert len(opened) == 1
    incident = opened[0]
    assert (incident.entity_kind, incident.type) == ("cluster", "network")
    return incident


CM_CHANGE = change("c_cm", COREDNS_CM, 30, category="config", fields=("data.Corefile",), summary=("changed",))
SERVICE_DELETE = change("c_svc", SERVICE, 45, category="network", op="delete", summary=("deleted",))


def test_s5_a_coredns_configmap_change_then_dns_probes_failing_names_the_change_and_says_dns() -> None:
    # The Service deletion is nearer in time, but a DNS failure is about the DNS components.
    incident = open_network(["probe_dns_success"], [SERVICE_DELETE, CM_CHANGE])
    assert incident.cause.rule == "network"
    assert incident.cause.change_id == "c_cm"
    assert "DNS probes failed on worker-1, worker-2, worker-3" in incident.likely_cause
    assert "cross-node" not in incident.likely_cause
    assert "Likely trigger: change c_cm" in incident.likely_cause
    assert set(incident.linked_changes) == {"c_cm", "c_svc"}


def test_an_unrelated_service_deletion_is_evidence_only_for_a_dns_failure() -> None:
    incident = open_network(["probe_dns_success"], [SERVICE_DELETE])
    assert incident.cause.change_id is None
    assert "Likely trigger" not in incident.likely_cause
    assert incident.linked_changes == ("c_svc",)
    assert incident.likely_cause.startswith("Pod network problem: DNS probes failed on")


def test_a_cross_node_drop_after_a_cni_change_still_names_the_cni_change() -> None:
    cni = change(
        "c_cni",
        "apps/DaemonSet/kube-system/calico-node",
        30,
        category="workload",
        fields=("spec.template.spec.containers[calico-node].image",),
    )
    nearer_dns = change("c_cm", COREDNS_CM, 40, category="config", fields=("data.Corefile",))
    incident = open_network(["probe_cross_node_success"], [nearer_dns, cni])
    assert incident.cause.change_id == "c_cni"
    assert "cross-node pod probes dropped on worker-1, worker-2, worker-3" in incident.likely_cause
    assert "DNS" not in incident.likely_cause


def test_a_network_category_change_is_a_trigger_for_a_cross_node_drop() -> None:
    policy = change("c_np", "networking.k8s.io/NetworkPolicy/s8/deny", 40, category="network")
    assert open_network(["probe_cross_node_success"], [policy]).cause.change_id == "c_np"


def test_dns_and_cross_node_drops_prefer_the_dns_component_then_the_network_infrastructure() -> None:
    kube_proxy = change(
        "c_kp", "apps/DaemonSet/kube-system/kube-proxy", 50, category="workload", fields=("x",)
    )
    both = ["probe_dns_success", "probe_cross_node_success"]
    incident = open_network(both, [kube_proxy, CM_CHANGE])
    assert incident.cause.change_id == "c_cm"
    assert "DNS probes failed on" in incident.likely_cause
    assert "cross-node pod probes dropped on" in incident.likely_cause
    # With no DNS change, the infrastructure change stands in.
    # (nearest in time within the tier: kube-proxy at 50 s, the Service deletion at 45 s)
    assert open_network(both, [kube_proxy, SERVICE_DELETE]).cause.change_id == "c_kp"


def test_a_dns_component_change_after_the_signal_started_is_no_trigger() -> None:
    late = change("c_late", COREDNS_CM, 80, category="config", fields=("data.Corefile",))
    incident = open_network(["probe_dns_success"], [late])
    assert incident.cause.change_id is None
    assert "Likely trigger" not in incident.likely_cause


def test_no_candidate_gives_a_likely_cause_with_no_trigger() -> None:
    incident = open_network(["probe_large_payload_success"], [])
    assert incident.cause.change_id is None
    assert incident.likely_cause.endswith("large-payload probes dropped on worker-1, worker-2, worker-3")


def test_the_trigger_survives_a_probe_kind_unknown_after_a_restore() -> None:
    engine = IncidentEngine()
    nodes = [node_state(node(n)) for n in NODES]
    changes = [CM_CHANGE, SERVICE_DELETE]
    detections = [probe_detection(n, ["probe_dns_success"]) for n in NODES]
    (opened,) = [
        u.incident
        for u in engine.evaluate(at(60), Inputs(nodes=nodes, detections=detections, changes=changes)).updates
    ]
    assert opened.cause.change_id == "c_cm"
    # The detections age out; the open incident goes on being evaluated without them.
    later = engine.evaluate(at(120), Inputs(nodes=nodes, detections=[], changes=changes))
    assert all(u.incident.cause.change_id == "c_cm" for u in later.updates)


@pytest.mark.parametrize(
    ("feature", "kind"),
    [
        ("probe_dns_success", "dns"),
        ("probe_cross_node_success", "cross_node_pod"),
        ("probe_cross_node_host_success", "cross_node_host"),
        ("probe_large_payload_success", "large_payload"),
        ("cpu_saturation", None),
        ("probe_", None),
    ],
)
def test_probe_kind_of_a_feature(feature: str, kind: str | None) -> None:
    assert probe_kind(feature) == kind


def test_a_detection_names_every_probe_in_its_signals() -> None:
    d = probe_detection("worker-1", ["probe_dns_success", "probe_large_payload_success", "cpu_saturation"])
    assert detection_probes(d) == ("dns", "large_payload")


def _view(obj: str, category: str = "workload", op: str = "update") -> ChangeView:
    v = view(change("c_x", obj, 0, category=category, op=op))
    assert v is not None
    return v


@pytest.mark.parametrize(
    ("obj", "expected"),
    [
        ("/ConfigMap/kube-system/coredns", True),
        ("apps/Deployment/kube-system/coredns", True),
        ("apps/Deployment/kube-system/kube-dns", True),
        ("/Service/kube-system/kube-dns", True),
        ("/ConfigMap/kube-system/node-local-dns", True),
        ("apps/DaemonSet/kube-system/node-local-dns", True),
        ("/ConfigMap/other/coredns", False),
        ("/ConfigMap/kube-system/kube-proxy", False),
        ("/Service/s8/s8-web", False),
    ],
)
def test_dns_component_by_name(obj: str, expected: bool) -> None:
    assert dns_component(_view(obj, "config")) is expected


def test_network_infrastructure_and_tiers() -> None:
    calico = _view("apps/DaemonSet/kube-system/calico-node")
    proxy = _view("/ConfigMap/kube-system/kube-proxy", "config")
    svc = _view(SERVICE, "network", "delete")
    dns = _view(COREDNS_CM, "config")
    assert all(network_infrastructure(v) for v in (calico, proxy, svc))
    assert not network_infrastructure(dns)
    assert [network_tier(v, ("dns",)) for v in (dns, calico, svc)] == [0, None, None]
    assert [network_tier(v, ("dns", "cross_node_pod")) for v in (dns, calico, svc)] == [0, 1, 1]
    assert [network_tier(v, ("cross_node_pod",)) for v in (dns, calico, svc)] == [None, 0, 0]
    assert [network_tier(v, ()) for v in (dns, calico, svc)] == [None, 0, 0]
