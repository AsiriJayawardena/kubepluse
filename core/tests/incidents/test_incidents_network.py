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


RESTART = change(
    "c_restart",
    "apps/Deployment/kube-system/coredns",
    31,
    category="workload",
    fields=("spec.template.metadata.annotations[kubectl.kubernetes.io/restartedAt]",),
    summary=("template annotation kubectl.kubernetes.io/restartedAt changed",),
)


def test_s5_the_corefile_edit_beats_the_restart_one_second_later() -> None:
    incident = open_network(["probe_dns_success"], [RESTART, CM_CHANGE])
    assert incident.cause.change_id == "c_cm"
    assert set(incident.linked_changes) == {"c_cm", "c_restart"}
    assert "Likely trigger: change c_cm" in incident.likely_cause


def test_a_bare_restart_is_the_trigger_when_it_is_the_only_candidate() -> None:
    assert open_network(["probe_dns_success"], [RESTART]).cause.change_id == "c_restart"


def test_a_restart_in_tier_0_beats_an_unrelated_tier_1_change() -> None:
    kube_proxy = change(
        "c_kp", "apps/DaemonSet/kube-system/kube-proxy", 50, category="workload", fields=("x",)
    )
    both = ["probe_dns_success", "probe_cross_node_success"]
    assert open_network(both, [kube_proxy, RESTART]).cause.change_id == "c_restart"


def test_a_change_mixing_a_restart_marker_with_content_is_not_restart_only() -> None:
    mixed = change(
        "c_mixed",
        "apps/Deployment/kube-system/coredns",
        20,
        category="workload",
        fields=("spec.template.metadata.annotations[kubectl.kubernetes.io/restartedAt]", "spec.replicas"),
    )
    assert open_network(["probe_dns_success"], [RESTART, mixed]).cause.change_id == "c_mixed"


def tail(engine: IncidentEngine, detections: list[DetectionRecord], t: int) -> list[Any]:
    nodes = [node_state(node(n)) for n in NODES]
    return engine.evaluate(at(t), Inputs(nodes=nodes, detections=detections, changes=[CM_CHANGE])).updates


def open_engine() -> IncidentEngine:
    engine = IncidentEngine()
    detections = [probe_detection(n, ["probe_dns_success"]) for n in NODES]
    assert any(u.kind == "opened" for t in (60, 75) for u in tail(engine, detections, t))
    return engine


def test_s5_tail_one_nodes_probe_detection_joins_the_open_cluster_incident() -> None:
    engine = open_engine()
    result = engine.evaluate(
        at(90),
        Inputs(
            nodes=[node_state(node(n)) for n in NODES],
            detections=[probe_detection("worker-2", ["probe_dns_success"], 85)],
            changes=[CM_CHANGE],
        ),
    )
    assert all(u.kind != "opened" for u in result.updates)
    (open_incident,) = result.open
    assert open_incident.entity_kind == "cluster"
    assert "worker-2" in open_incident.likely_cause


def run(
    engine: IncidentEngine,
    t: int,
    detections: list[DetectionRecord],
    changes: list[dict[str, Any]] | None = None,
) -> list[Any]:
    nodes = [node_state(node(n)) for n in NODES]
    inputs = Inputs(nodes=nodes, detections=detections, changes=[CM_CHANGE] if changes is None else changes)
    return engine.evaluate(at(t), inputs).updates


def test_one_nodes_probe_detection_with_no_open_cluster_incident_stays_on_its_node() -> None:
    engine = IncidentEngine()
    updates = run(engine, 60, [probe_detection("worker-2", ["probe_dns_success"], 60)])
    updates += run(engine, 75, [probe_detection("worker-2", ["probe_dns_success"], 60)])
    assert all(u.incident.entity_kind != "cluster" for u in updates)


def test_one_node_alone_holds_open_after_seconds_then_opens_a_node_network_incident() -> None:
    engine = IncidentEngine()
    d60 = probe_detection("worker-2", ["probe_dns_success"], 60)
    d120 = probe_detection("worker-2", ["probe_dns_success"], 120)
    assert not run(engine, 60, [d60])
    assert not run(engine, 120, [d60, d120])
    assert not run(engine, 150, [d120])  # 90 s from the first detection's ts
    (update,) = run(engine, 180, [d120])  # 120 s from it
    incident = update.incident
    assert update.kind == "opened"
    assert (incident.entity_kind, incident.type, incident.cause.rule) == ("node", "network", "network")
    assert incident.severity == "medium"
    assert incident.likely_cause.startswith(
        "Pod network problem on worker-2: DNS probes failed. Likely trigger"
    )
    assert "worker-1" not in incident.likely_cause
    assert incident.cause.change_id == "c_cm"


def test_a_late_detection_holds_from_its_ts_not_when_it_was_scored() -> None:
    engine = IncidentEngine()
    late = detection_from_dict(
        {
            **probe_detection("worker-2", ["probe_dns_success"], 60).to_dict(),
            "late": True,
            "evaluated_at": ts(170),
        }
    )
    assert not run(engine, 170, [late])
    (update,) = run(engine, 185, [late])
    assert update.kind == "opened"
    assert update.incident.type == "network"


def test_a_node_network_incident_ranks_dns_first_then_the_restart_only_change() -> None:
    engine = IncidentEngine()
    d = [probe_detection("worker-2", ["probe_dns_success"], t) for t in (60, 120)]
    changes = [SERVICE_DELETE, RESTART, CM_CHANGE]
    run(engine, 60, d[:1], changes)
    run(engine, 120, d, changes)
    (update,) = run(engine, 180, d[1:], changes)
    assert update.incident.cause.change_id == "c_cm"
    assert set(update.incident.linked_changes) == {"c_cm", "c_restart", "c_svc"}


def test_s5_race_worker2_first_then_all_nodes_gives_one_cluster_incident() -> None:
    engine = IncidentEngine()
    first = probe_detection("worker-2", ["probe_dns_success"], 60)
    assert not run(engine, 75, [first])
    assert not run(engine, 105, [first])
    everyone = [probe_detection(n, ["probe_dns_success"], 120) for n in NODES]
    opened = [u for t in (120, 135, 150, 180, 210) for u in run(engine, t, [first, *everyone])]
    incidents = [u.incident for u in opened if u.kind == "opened"]
    assert [(i.entity_kind, i.type) for i in incidents] == [("cluster", "network")]
    assert incidents[0].cause.change_id == "c_cm"


def test_a_non_probe_node_detection_still_opens_at_once() -> None:
    engine = IncidentEngine()
    cpu = probe_detection("worker-2", ["cpu_saturation"], 60)
    (update,) = run(engine, 60, [cpu])
    assert (update.kind, update.incident.entity_kind, update.incident.type) == ("opened", "node", "unknown")


def test_a_down_node_still_absorbs_probe_detections() -> None:
    engine = open_engine()
    nodes = [node_state(node(n, ready="False")) if n == "worker-3" else node_state(node(n)) for n in NODES]
    result = engine.evaluate(
        at(90),
        Inputs(nodes=nodes, detections=[probe_detection("worker-2", ["probe_dns_success"], 85)], changes=[]),
    )
    assert not any(u.incident.entity_kind == "node" and u.incident.type == "unknown" for u in result.updates)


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
