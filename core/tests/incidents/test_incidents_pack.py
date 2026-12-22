"""Incident evidence packs (data-formats §9): items, order, budget and redaction."""

from __future__ import annotations

import dataclasses
from typing import Any

import yaml

from incidentfixtures import (
    BACKOFF_PULL,
    CM_CANARY,
    ENV_CANARY,
    NOT_FOUND,
    NOT_READY_UNKNOWN,
    REGISTRY,
    all_texts,
    at,
    deployment,
    event,
    events,
    image_change,
    node,
    node_state,
    pod,
    pods,
    reduced,
    service,
    ts,
)
from kubepulse.incidents import (
    Incident,
    IncidentEngine,
    Inputs,
    LogTemplate,
    Maintenance,
    WorkloadState,
    build_incident_pack,
    detection_from_dict,
)
from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor

DEPLOY = "apps/Deployment/s14/s14-web"
NEW_POD = "s14-web-7f4b8c9d6-xxxxx"
IP = "10.244.1.7"


def s14_world() -> dict[str, Any]:
    change, new_deployment = image_change("v2")
    new_deployment["spec"]["template"]["spec"]["volumes"] = [
        {"name": "config", "configMap": {"name": "app-config"}}
    ]
    failing = pod(
        NEW_POD,
        template_hash="7f4b8c9d6",
        image=f"{REGISTRY}/s14-web:v2",
        phase="Pending",
        ready=False,
        waiting=("ErrImagePull", NOT_FOUND),
        configmap_name="app-config",
    )
    raw_events = [
        event(
            "Failed",
            f'Failed to pull image "{REGISTRY}/s14-web:v2": {NOT_FOUND}',
            name=NEW_POD,
            first=ts(10),
            last=ts(200),
        ),
        event("BackOff", BACKOFF_PULL, name=NEW_POD, first=ts(12), last=ts(190), type_="Normal"),
        event(
            "Pulling",
            f'Pulling image "{REGISTRY}/s14-web:v2" from {IP}',
            name=NEW_POD,
            first=ts(5),
            last=ts(180),
            type_="Normal",
        ),
        event(
            "Scheduled", "Successfully assigned s14/other to worker-2", name="other", first=ts(1), last=ts(1)
        ),
    ]
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "app-config", "namespace": "s14"},
        "data": {"app.yaml": f"secret: {CM_CANARY}"},
    }
    objects = {
        DEPLOY: reduced(new_deployment),
        f"/Pod/s14/{NEW_POD}": reduced(failing),
        "/ConfigMap/s14/app-config": reduced(cm),
        "/Service/s14/s14-web": service("s14-web", {"app": "s14-web"}),
        "/Service/s14/other": service("other", {"app": "other"}),
        "/Node//worker-1": reduced(node("worker-1")),
        "/Node//worker-2": reduced(node("worker-2")),
    }
    pod_states = pods(failing)
    nodes = [node_state(node("worker-1")), node_state(node("worker-2"))]
    engine = IncidentEngine()
    for t in range(15, 151, 15):
        engine.evaluate(
            at(t),
            Inputs(
                pods=pod_states,
                nodes=nodes,
                events=events(*raw_events),
                workloads={DEPLOY: WorkloadState(DEPLOY, 3, 3)},
                changes=[change],
            ),
        )
    (incident,) = engine.incidents()
    return {
        "incident": incident,
        "change": change,
        "events": events(*raw_events),
        "pods": pod_states,
        "nodes": nodes,
        "objects": objects,
    }


def build(world: dict[str, Any], budget: int = 6000, **extra: Any) -> Any:
    return build_incident_pack(
        world["incident"],
        redactor=Redactor(),
        max_context_tokens=budget,
        events=world["events"],
        pods=world["pods"],
        nodes=world["nodes"],
        changes=[world["change"]],
        objects=world["objects"],
        workload=WorkloadState(DEPLOY, 3, 3),
        **extra,
    )


def test_s14_pack_items_in_table_order_with_the_change_and_its_rollback() -> None:
    world = s14_world()
    pack = build(world)
    assert pack.ids == ["I1", "E1", "E2", "E3", "S1", "C1", "G1", "G2", "G3", "G4", "G5", "G6"]
    assert [i.kind for i in pack.items] == [
        "incident",
        "event",
        "event",
        "event",
        "status",
        "change",
        "yaml",
        "yaml",
        "configmap-keys",
        "configmap-keys",
        "yaml",
        "node-labels",
    ]
    by_id = {i.id: i for i in pack.items}
    assert by_id["C1"].source == f"change {world['change'].id}"
    change = yaml.safe_load(by_id["C1"].text)
    assert change["rollback"] == {"possible": True, "reason": None}
    assert change["diff"]["ops"][0]["before"] == f"{REGISTRY}/s14-web:v1"
    incident = yaml.safe_load(by_id["I1"].text)
    assert incident["type"] == "image_pull"
    assert incident["availability"] == {"desired": 3, "available": 3}
    assert "analyses" not in incident
    # Events newest first, only about the incident's objects (not the other pod's "Scheduled").
    assert [yaml.safe_load(by_id[f"E{n}"].text)["reason"] for n in (1, 2, 3)] == [
        "Failed",
        "BackOff",
        "Pulling",
    ]
    assert [i.source for i in pack.items if i.id.startswith("G")] == [
        f"object {DEPLOY}",
        f"pod spec /Pod/s14/{NEW_POD}",
        "configmap /ConfigMap/s14/app-config",
        "configmap /ConfigMap/s14/app-config-env",
        "object /Service/s14/s14-web",
        "nodes worker-1",
    ]
    assert yaml.safe_load(by_id["G3"].text) == {
        "kind": "ConfigMap",
        "namespace": "s14",
        "name": "app-config",
        "keys": ["app.yaml"],
    }
    # A referenced ConfigMap the cache does not hold is shown as missing (config_error evidence).
    assert yaml.safe_load(by_id["G4"].text)["missing"] is True
    assert pack.metadata["dropped"] == []
    assert pack.metadata["missing"] == []
    assert pack.metadata["log_templates"]["count"] == 0
    assert "core does not read them yet" in pack.metadata["log_templates"]["note"]
    assert pack.metadata["token_estimate"] <= 6000


def test_every_item_is_redacted_and_no_hidden_value_leaks() -> None:
    world = s14_world()
    pack = build(world)
    sent, real = all_texts(pack.sent), all_texts(pack.items)
    for canary in (ENV_CANARY, CM_CANARY):
        assert canary not in sent
        assert canary not in real
    assert IP not in sent
    assert IP in real  # restored for the in-cluster evidence check
    assert "IP_1" in sent
    assert "worker-1" not in sent  # node names are learned and masked consistently
    assert "worker-1" in real
    hosts = {i.id: i.text for i in pack.sent}
    assert "HOST_1" in hosts["S1"]
    assert "HOST_1" in hosts["G6"]
    assert pack.metadata["redaction"]["mask"] == ["hostnames", "ips", "tokens"]
    assert pack.metadata["redaction"]["placeholders"]["IP"] == 1
    stored = pack.stored()
    assert all(set(item) == {"id", "kind", "source"} for item in stored["items"])


def test_budget_keeps_i1_and_drops_items_in_priority_order() -> None:
    world = s14_world()
    full = build(world)
    i1_cost = -(-len(full.sent[0].text) // 4)
    change_cost = -(-len(next(i for i in full.sent if i.id == "C1").text) // 4)
    pack = build(world, budget=i1_cost + change_cost)
    assert pack.ids == ["I1", "C1"]  # C is the first to go in after I1
    dropped = pack.metadata["dropped"]
    kinds = [source.split(" ", 1)[0] for source in dropped]
    assert kinds == [
        "pod",
        "event",
        "event",
        "event",
        "object",
        "pod",
        "configmap",
        "configmap",
        "object",
        "nodes",
    ]
    assert dropped[0] == f"pod /Pod/s14/{NEW_POD}"  # S before E
    tiny = build(world, budget=20)
    assert tiny.ids == ["I1"]
    assert tiny.sent[0].text.endswith("…[truncated]")
    assert tiny.metadata["token_estimate"] <= 20


def test_missing_change_records_and_objects_are_named() -> None:
    world = s14_world()
    pack = build_incident_pack(world["incident"], redactor=Redactor(), max_context_tokens=6000)
    assert pack.ids == ["I1"]
    assert pack.metadata["missing"] == [f"change {world['change'].id}", f"object {DEPLOY}"]


def test_node_incident_pack_has_node_status_events_and_detections() -> None:
    engine = IncidentEngine()
    down = node("worker-2", ready="Unknown", since=ts(45), **NOT_READY_UNKNOWN)
    det = detection_from_dict(
        {
            "id": "d_3f2a9c1b7e6d5a40",
            "ts": ts(60),
            "detector": "rules",
            "mode": "baseline",
            "entity_kind": "node",
            "entity": "worker-2",
            "risk": 1.0,
            "contributing_signals": [
                {"feature": "node_ready", "entity": "worker-2", "delta": -1.0, "weight": 1.0}
            ],
            "explanation": "Node worker-2 is not ready.",
        }
    )
    nodes = [node_state(node("worker-1")), node_state(down, agent="silent", agent_since=ts(30))]
    node_event = event(
        "NodeNotReady",
        "Node worker-2 status is now: NodeNotReady",
        kind="Node",
        name="worker-2",
        first=ts(45),
        last=ts(45),
        controller="node-controller",
    )
    result = engine.evaluate(at(60), Inputs(nodes=nodes, detections=[det], events=events(node_event)))
    (update,) = result.updates
    incident: Incident = update.incident
    templates = [
        LogTemplate("/Node//worker-2", "kubelet: <*> PLEG is not healthy", 4, ts(40), ts(55), True),
    ]
    pack = build_incident_pack(
        incident,
        redactor=Redactor(),
        max_context_tokens=6000,
        nodes=nodes,
        detections=[det],
        events=events(node_event),
        objects={"/Node//worker-2": reduced(down)},
        log_templates=templates,
    )
    assert pack.ids == ["I1", "E1", "S1", "L1", "D1", "G1"]
    status = yaml.safe_load(pack.items[2].text)
    assert status["agent"] == "silent"
    assert {c["type"]: c["status"] for c in status["conditions"]}["Ready"] == "Unknown"
    assert pack.items[4].source == "detection d_3f2a9c1b7e6d5a40"
    assert pack.metadata["log_templates"] == {"count": 1}
    assert "worker-2" not in all_texts(pack.sent)


def test_kb_items_of_linked_findings() -> None:
    world = s14_world()
    entry = KBEntry.from_dict(
        {
            "id": "test-readiness-entry",
            "title": "Test entry",
            "component": "kubelet",
            "change_type": "readiness",
            "applies": {"trigger": "any_upgrade"},
            "severity": "medium",
            "check": {"kind": "pdb_blocks_drain", "params": {}},
            "message": "A test KB entry.",
            "sources": [{"url": "https://example.com/test", "kind": "docs", "retrieved": "2026-12-17"}],
            "review": {"status": "draft"},
        }
    )
    incident = world["incident"]
    linked = Incident.from_dict({**incident.to_dict(), "linked_findings": ["f_1", "f_2"]})
    findings = [
        {"id": "f_1", "kb_id": "test-readiness-entry", "object": DEPLOY},
        {"id": "f_2", "kb_id": "not-in-the-kb", "object": DEPLOY},
    ]
    pack = build_incident_pack(
        linked,
        redactor=Redactor(),
        max_context_tokens=6000,
        findings=findings,
        kb_entries={entry.id: entry},
    )
    assert [i.id for i in pack.items if i.kind == "kb"] == ["K1"]
    assert pack.items[-1].source == "kb test-readiness-entry"
    assert "kb entry for finding f_2" in pack.metadata["missing"]


def test_i1_carries_planned_maintenance_only_for_a_tagged_incident() -> None:
    """data-formats §9 "Planned maintenance": the `maintenance` object is evidence for a tagged
    incident; an untagged I1 is unchanged (the pinned S14 prompt hash), and the flag is never sent."""
    world = s14_world()
    plain = yaml.safe_load(next(i for i in build(world).items if i.id == "I1").text)
    assert "maintenance" not in plain
    assert "during_maintenance" not in plain
    tagged_incident = dataclasses.replace(
        world["incident"],
        maintenance=Maintenance(
            node="worker-2", change_id="c_00000000000000c1", since=ts(0), manager="kubectl-cordon"
        ),
    )
    tagged = yaml.safe_load(
        next(i for i in build({**world, "incident": tagged_incident}).items if i.id == "I1").text
    )
    assert "during_maintenance" not in tagged
    assert tagged["maintenance"]["change_id"] == "c_00000000000000c1"
    assert tagged["maintenance"]["until"] is None


def test_the_same_inputs_give_the_same_pack() -> None:
    first, second = build(s14_world()), build(s14_world())
    assert [i.to_dict() for i in first.sent] == [i.to_dict() for i in second.sent]
    assert first.metadata == second.metadata


def test_deployment_object_text_never_shows_env_literals() -> None:
    world = s14_world()
    g1 = next(i for i in build(world).items if i.id == "G1")
    assert yaml.safe_load(g1.text)["spec"]["template"]["spec"]["containers"][0]["env"] == [
        {"name": "MODE", "value": "<redacted>"}
    ]
    assert deployment()["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] == ENV_CANARY
