"""Planned maintenance through core's incident controller (data-formats §9, Lifecycle "Planned
maintenance" and "Core"; api.md "Incidents"; option A, 2026-12-22).

A real `CoreService` over the fake API server and a SQLite store, the journal's records written to
the store when they happen. Covered:

- a drain whose pinned pods stay Pending past openAfterSeconds: one incident, tagged and lowered,
  with `during_maintenance` in its SSE data, served by `GET /incidents?maintenance=true` and the
  detail; a leader change restores it with the tag, and the next leader sets `until` at the uncordon
  and keeps the lowered severity;
- a cordon made long before the incident is read from the node's history in the store
  (`node_changes`); a store error there tags nothing and is counted (stage `node_changes`).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from incidentcore import Replica, sample
from incidentfixtures import (
    NOT_READY_UNKNOWN,
    VOLUME_MESSAGE,
    cordon_state,
    deployment,
    drain_records,
    node,
    pod,
    ts,
)
from kubepulse.service.incidents import NODE_CHANGE_ROWS
from kubepulse.store.repo import ChangeFilter, IncidentFilter

STEP = 15
API = "apps/Deployment/shop/api"
NOTE = " (during planned maintenance on worker-2)"


class _Proxy:
    def __init__(self, store: Any, **overrides: Any) -> None:
        self._store = store
        self._overrides = overrides

    def __getattr__(self, name: str) -> Any:
        return self._overrides.get(name) or getattr(self._store, name)


def drain_cluster(replica: Replica, *, uncordon_s: int, ready_at: int) -> Callable[[int], None]:
    """`kubectl drain worker-2` at 0: the two `api` pods (their volumes pinned to worker-2) are
    re-created Pending at 35 s, scheduled back at the uncordon and Ready at `ready_at`. The journal's
    records reach the store when they happen."""
    records = drain_records(cordon_s=0, uncordon_s=uncordon_s)
    written: set[str] = set()

    def cluster(t: int) -> None:
        due = [r for r in records if r.id not in written and r.ts <= ts(t)]
        if due:
            replica.changes(due)
            written.update(r.id for r in due)
        cordoned = 0 <= t < uncordon_s
        worker2 = cordon_state("worker-2", rv=str(70 + t), unschedulable=cordoned, taint=False, managed=[])
        if t < 35:
            api_pods = [
                pod(
                    f"api-5b6c7d8e9-{s}",
                    namespace="shop",
                    owner="api",
                    template_hash="5b6c7d8e9",
                    node="worker-2",
                )
                for s in ("o1ooo", "o2ooo")
            ]
        elif t < uncordon_s:
            api_pods = [
                pod(
                    f"api-5b6c7d8e9-{s}",
                    namespace="shop",
                    owner="api",
                    template_hash="5b6c7d8e9",
                    node=None,
                    phase="Pending",
                    ready=False,
                    unschedulable=(VOLUME_MESSAGE, ts(35)),
                )
                for s in ("p1ppp", "p2ppp")
            ]
        else:
            api_pods = [
                pod(
                    f"api-5b6c7d8e9-{s}",
                    namespace="shop",
                    owner="api",
                    template_hash="5b6c7d8e9",
                    node="worker-2",
                    ready=t >= ready_at,
                    ready_since=ts(ready_at if t >= ready_at else uncordon_s),
                )
                for s in ("p1ppp", "p2ppp")
            ]
        available = 2 if t < 15 or t >= ready_at else 0
        replica.objects(
            node("cp-1", control_plane=True),
            node("worker-1"),
            worker2,
            deployment("api", "shop", replicas=2, available=available),
            *api_pods,
        )

    return cluster


def drive(replica: Replica, cluster: Callable[[int], None], start: int, end: int) -> None:
    for t in range(start, end + 1, STEP):
        cluster(t)
        assert replica.round(t) == "ok"


def test_a_drain_incident_is_tagged_served_and_keeps_its_tag_across_a_leader_change(tmp_path: Path) -> None:
    first = Replica(tmp_path / "a")
    cordon = drain_records(cordon_s=0, uncordon_s=240)[0]
    try:
        drive(first, drain_cluster(first, uncordon_s=240, ready_at=270), 15, 180)
        (opened,) = first.of("incident.opened")
        assert opened == {
            "id": opened["id"],
            "entity_kind": "workload",
            "entity": API,
            "type": "unschedulable",
            "severity": "high",  # none available is critical; one level lower during maintenance
            "during_maintenance": True,
            "opened_at": ts(165),
            "reopened": False,
        }
        stored = first.store.get_incident(opened["id"])
        assert stored is not None
        assert stored["during_maintenance"] is True
        assert stored["maintenance"] == {
            "node": "worker-2",
            "nodes": ["worker-2"],
            "change_id": cordon.id,
            "manager": "kubectl.exe",
            "since": ts(0),
            "until": None,
            "rollout_id": None,
        }
        assert stored["likely_cause"].endswith(NOTE)
        assert cordon.id in stored["linked_changes"]

        with first.client() as client:
            tagged = client.get("/api/v1/incidents", params={"maintenance": "true"}).json()["items"]
            assert [i["id"] for i in tagged] == [opened["id"]]
            assert tagged[0]["maintenance"]["change_id"] == cordon.id
            assert client.get("/api/v1/incidents", params={"maintenance": "false"}).json()["items"] == []
            assert client.get("/api/v1/incidents", params={"maintenance": "yes"}).status_code == 400
            detail = client.get(f"/api/v1/incidents/{opened['id']}").json()
        assert detail["during_maintenance"] is True
        assert detail["maintenance"]["node"] == "worker-2"
        assert detail["maintenance"]["nodes"] == ["worker-2"]
        (linked_cordon,) = [c for c in detail["changes"] if c["id"] == cordon.id]
        assert linked_cordon["likely_trigger"] is True  # the trigger rules pick it for a Pending pod
    finally:
        first.close()

    # The next leader restores the incident from the store, tag included, and follows the uncordon.
    second = Replica(tmp_path / "b", store=first.store)
    try:
        drive(second, drain_cluster(second, uncordon_s=240, ready_at=270), 195, 1500)
        assert second.of("incident.opened") == []
        updated = second.of("incident.updated")
        ended = [u for u in updated if "maintenance" in u["fields"]]
        assert ended
        assert ended[0]["during_maintenance"] is True
        (resolved,) = second.of("incident.resolved")
        assert resolved["id"] == opened["id"]
        assert resolved["during_maintenance"] is True
        assert {e["severity"] for e in [*updated, resolved]} == {"high"}  # recovered inside the cap
        final = second.store.get_incident(opened["id"])
        assert final is not None
        assert final["maintenance"]["until"] == ts(240)
        assert final["during_maintenance"] is True
    finally:
        second.close()


def outage_cluster(replica: Replica) -> Callable[[int], None]:
    """worker-2, cordoned two hours ago (still), stops reporting at 45 s: Ready Unknown."""

    def cluster(t: int) -> None:
        down = t >= 45
        worker2 = node(
            "worker-2",
            ready="Unknown" if down else "True",
            since=ts(45) if down else ts(-86400),
            **(NOT_READY_UNKNOWN if down else {}),
        )
        worker2["spec"]["unschedulable"] = True
        replica.objects(node("cp-1", control_plane=True), node("worker-1"), worker2)

    return cluster


def test_a_cordon_made_hours_before_is_read_from_the_nodes_history(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        cordon = drain_records(cordon_s=-7200, uncordon_s=10**6)[0]
        replica.changes([cordon])
        drive(replica, outage_cluster(replica), 15, 300)
        (opened,) = replica.of("incident.opened")
        assert (opened["entity"], opened["type"]) == ("/Node//worker-2", "node_down")
        assert opened["during_maintenance"] is True
        assert opened["severity"] == "medium"
        stored = replica.store.get_incident(opened["id"])
        assert stored is not None
        assert (stored["maintenance"]["change_id"], stored["maintenance"]["since"]) == (cordon.id, ts(-7200))
    finally:
        replica.close()


def watching_rollout(action: str | None) -> dict[str, Any]:
    recommendation = (
        {"rollout_id": "r_000000000001", "ts": ts(0), "action": action, "risk": 0.9} if action else None
    )
    return {
        "id": "r_000000000001",
        "cr_name": None,
        "cr_uid": None,
        "origin": "core",
        "phase": "Watching",
        "reason": None,
        "kind": "manual",
        "from_version": "1.30",
        "to_version": "1.31",
        "started_at": ts(-60),
        "ended_at": None,
        "cohorts": {"upgraded": ["cp-1"], "pending": ["worker-1", "worker-2"]},
        "current_step": None,
        "action": action,
        "risk": 0.9 if action else None,
        "recommendation": recommendation,
        "hysteresis": None,
        "status": None,
    }


def test_the_watched_rollouts_pause_lifts_the_cap_through_the_store(tmp_path: Path) -> None:
    """Review 2026-12-22 m1: the rollout row's latest recommendation reaches the engine; once it is
    `pause`, the incident on a node of that rollout gets its full severity (the tag stays)."""
    replica = Replica(tmp_path)
    try:
        replica.changes([drain_records(cordon_s=-7200, uncordon_s=10**6)[0]])
        replica.store.save_rollout(watching_rollout("continue"))
        drive(replica, outage_cluster(replica), 15, 300)
        (opened,) = replica.of("incident.opened")
        assert (opened["during_maintenance"], opened["severity"]) == (True, "medium")
        replica.store.save_rollout(watching_rollout("pause"))
        drive(replica, outage_cluster(replica), 315, 345)
        raised = [u for u in replica.of("incident.updated") if "severity" in u["fields"]]
        assert [(u["severity"], u["during_maintenance"]) for u in raised] == [("high", True)]
    finally:
        replica.close()


def test_a_store_error_in_node_changes_tags_nothing_and_is_counted(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        replica.changes([drain_records(cordon_s=-7200, uncordon_s=10**6)[0]])
        real = replica.store.list_changes

        def list_changes(flt: ChangeFilter, *, limit: int, **kw: Any) -> Any:
            if flt.object_key == "/Node//worker-2" and limit == NODE_CHANGE_ROWS:
                raise RuntimeError("store down")
            return real(flt, limit=limit, **kw)

        replica.controller.store = _Proxy(replica.store, list_changes=list_changes)
        errors_before = sample("kubepulse_core_incident_errors_total", stage="node_changes")
        drive(replica, outage_cluster(replica), 15, 165)
        (opened,) = replica.of("incident.opened")
        assert opened["during_maintenance"] is False
        assert opened["severity"] == "high"
        assert sample("kubepulse_core_incident_errors_total", stage="node_changes") == errors_before + 1
        assert replica.controller.report()["errors"] == {"node_changes": "RuntimeError"}
        items = replica.store.list_incidents(IncidentFilter(maintenance=False), limit=10).items
        assert [i["id"] for i in items] == [opened["id"]]
    finally:
        replica.close()
