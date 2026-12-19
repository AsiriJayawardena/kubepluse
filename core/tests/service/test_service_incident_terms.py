"""The incident controller across leader terms, Lease outages and store outages (`service/incidents.py`;
data-formats §9 "Core"; review 2026-12-18, m3 to m6 and nits).

- m3: an evaluation still running when the term ends stores nothing more; a restore that finds two
  open incidents for one entity keeps the newest and stores the other as resolved;
- m4: with `agent.enabled`, nothing is evaluated before the first agent Lease list (a failover keeps
  agent-silent findings open instead of resolving and re-opening them); while the Lease informer
  reports a failure, agents are `unknown`: a down node opens as `node_down.no_agent` and moves up once
  the agents are known again, and agent-problem findings are left as they are;
- m5: updates kept across failed writes are merged per incident (first open, final state, merged
  fields), a long outage loses no `resolved`, and the cap drops still-open incidents first;
- m6: `kubepulse_core_incidents_open` starts at 0 and drops to 0 when the term ends;
- nits: an agent problem's `evidence.detections` follows the current detections; with
  `incidents.enabled: false` the retention job resolves agent-problem findings an earlier run left.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from incidentcore import Replica, sample
from incidentfixtures import (
    BACKOFF_PULL,
    NOT_FOUND,
    NOT_READY_UNKNOWN,
    REGISTRY,
    at,
    image_change,
    node,
    pod,
    ts,
)
from kubepulse.incidents import AgentProblem, Incident, IncidentUpdate
from kubepulse.incidents.model import TYPES, Cause
from kubepulse.service import incidents as incidents_module
from kubepulse.service.incidents import (
    AGENT_PROBLEM_KB_ID,
    IncidentController,
    _cap_pending,
    _Pending,
    agent_problem_finding,
)
from kubepulse.store.repo import FindingFilter, IncidentFilter

DEPLOY = "apps/Deployment/s14/s14-web"
NEW_HASH = "7f4b8c9d6"
STEP = 15
OPEN_GAUGE = "kubepulse_core_incidents_open"


def bad_pod(t: float) -> dict[str, Any]:
    waiting = ("ErrImagePull", NOT_FOUND) if (int(t) // STEP) % 2 == 0 else ("ImagePullBackOff", BACKOFF_PULL)
    return pod(
        f"s14-web-{NEW_HASH}-xxxxx",
        template_hash=NEW_HASH,
        image=f"{REGISTRY}/s14-web:v2",
        phase="Pending",
        ready=False,
        waiting=waiting,
    )


def s14(replica: Replica) -> Callable[..., None]:
    change, new_deployment = image_change("v2", at_s=0)
    replica.changes([change])

    def cluster(t: float, failing: bool = True) -> None:
        old = [pod(f"s14-web-6c8d9f7b5-{s}") for s in ("aaaaa", "bbbbb", "ccccc")]
        fixed = pod(f"s14-web-{NEW_HASH}-xxxxx", template_hash=NEW_HASH, image=f"{REGISTRY}/s14-web:v2")
        new = [] if t < 10 else [bad_pod(t) if failing else fixed]
        replica.objects(new_deployment, node("worker-1"), *old, *new)

    return cluster


def drive(replica: Replica, cluster: Callable[..., None], start: int, end: int, **kw: Any) -> list[str]:
    results = []
    for t in range(start, end + 1, STEP):
        cluster(t, **kw)
        results.append(replica.round(t))
    return results


def node_down(t: float, *, down_from: float = 45) -> list[dict[str, Any]]:
    """cp-1 and worker-1 Ready; worker-2 NotReady (Unknown) from `down_from`."""
    down = t >= down_from
    worker2 = node(
        "worker-2",
        ready="Unknown" if down else "True",
        since=ts(down_from) if down else ts(-86400),
        **(NOT_READY_UNKNOWN if down else {}),
    )
    return [node("cp-1", control_plane=True), node("worker-1"), worker2]


def agent_findings(replica: Replica) -> list[dict[str, Any]]:
    return replica.store.list_findings(FindingFilter(kb_id=AGENT_PROBLEM_KB_ID, status=None), limit=10).items


class Writes:
    """The real store, recording every write the controller makes."""

    def __init__(self, store: Any) -> None:
        self._store = store
        self.writes: list[str] = []

    def save_incidents(self, docs: Any) -> None:
        self.writes.append("save_incidents")
        self._store.save_incidents(docs)

    def touch_incidents(self, seen: Any) -> None:
        self.writes.append("touch_incidents")
        self._store.touch_incidents(seen)

    def sync_runtime_findings(self, kb_id: str, findings: Any) -> Any:
        self.writes.append("sync_runtime_findings")
        return self._store.sync_runtime_findings(kb_id, findings)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


# ---------------------------------------------------------------- m3, m6: the end of a term


def test_an_evaluation_running_when_the_term_ends_stores_nothing_and_the_gauges_drop(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        cluster = s14(replica)
        drive(replica, cluster, 0, 300)
        assert sample(OPEN_GAUGE, type="image_pull") == 1
        writes = Writes(replica.store)
        replica.controller.store = writes  # type: ignore[assignment]
        entered, gate = threading.Event(), threading.Event()
        real_inputs = replica.controller._inputs

        def slow_inputs(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            assert gate.wait(10)
            return real_inputs(*args, **kwargs)

        replica.controller._inputs = slow_inputs  # type: ignore[method-assign]
        cluster(315)
        replica.clock.now = at(315).timestamp()

        async def lose_the_lease() -> None:
            task = asyncio.create_task(replica.controller.run())
            assert await asyncio.to_thread(entered.wait, 10)  # the round is on the worker thread
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            assert all(sample(OPEN_GAUGE, type=t) == 0 for t in TYPES)  # dropped with the term
            gate.set()
            # The single worker thread runs this after the slow round has finished.
            await asyncio.to_thread(lambda: replica.controller._pool().submit(lambda: None).result(10))

        asyncio.run(asyncio.wait_for(lose_the_lease(), timeout=30))
        assert writes.writes == []  # the late round stored nothing
        assert replica.controller.running is False
        assert replica.store.get_incident(replica.of("incident.opened")[0]["id"])["last_signal_at"] == ts(300)  # type: ignore[index]
    finally:
        replica.close()


def test_the_open_gauges_start_at_zero(tmp_path: Path) -> None:
    replica = Replica(tmp_path / "a")
    try:
        incidents_module.INCIDENTS_OPEN.labels(type="crash_loop").set(7)
        IncidentController(
            replica.core.settings,
            cache=replica.core.cache,
            store=replica.store,
            heartbeats=replica.core.heartbeats,
            publish=lambda *_: None,
        ).close()
        assert all(sample(OPEN_GAUGE, type=t) == 0 for t in TYPES)
    finally:
        replica.close()


def test_a_restore_with_two_open_incidents_for_one_entity_keeps_the_newest(tmp_path: Path) -> None:
    first = Replica(tmp_path / "a")
    cluster = s14(first)
    drive(first, cluster, 0, 300)
    (kept,) = first.store.list_incidents(IncidentFilter(), limit=10).items
    # An old leader's late write left a second open row for the same Deployment, opened earlier.
    stored = first.store.get_incident(kept["id"])
    assert stored is not None
    duplicate = dataclasses.replace(
        Incident.from_dict(stored), id="i_00000000000000d1", opened_at=ts(100), last_signal_at=ts(290)
    )
    first.store.save_incidents([duplicate.to_dict()])
    first.close()

    second = Replica(tmp_path / "b", store=first.store)
    try:
        cluster2 = s14(second)
        cluster2(315)
        assert second.round(315) == "ok"
        open_ids = [
            i["id"] for i in second.store.list_incidents(IncidentFilter(states=("open",)), limit=10).items
        ]
        assert open_ids == [kept["id"]]
        row = second.store.get_incident(duplicate.id)
        assert row is not None
        assert (row["state"], row["resolved_at"]) == ("resolved", ts(315))
        assert [r["id"] for r in second.of("incident.resolved")] == [duplicate.id]
        assert sample(OPEN_GAUGE, type="image_pull") == 1
        drive(second, cluster2, 330, 360)
        assert second.of("incident.opened") == []  # the kept one goes on; nothing new opens
    finally:
        second.close()


# ---------------------------------------------------------------- m4: agent Leases


def test_with_agents_enabled_nothing_is_evaluated_before_the_first_lease_list(tmp_path: Path) -> None:
    replica = Replica(tmp_path, agent=True)
    try:
        replica.objects(*node_down(15))
        assert replica.round(15) == "idle"
        assert replica.controller.report()["evaluations"] == 0
        replica.leases({"cp-1": 15, "worker-1": 15, "worker-2": 15})
        assert replica.round(30) == "ok"
    finally:
        replica.close()


def test_agent_silent_findings_survive_a_failover_before_the_first_lease_list(tmp_path: Path) -> None:
    """On failover the new leader used to read every agent as `missing`: the finding resolved, then
    re-opened once the Leases were listed."""
    objects = [node("cp-1", control_plane=True), node("worker-1")]
    first = Replica(tmp_path / "a", agent=True)
    for t in range(15, 120 + 1, STEP):
        first.objects(*objects)
        first.leases({"cp-1": t, "worker-1": 0})  # worker-1's agent is silent on a Ready node
        assert first.round(t) == "ok"
    (finding,) = agent_findings(first)
    assert finding["status"] == "open"
    first.close()

    second = Replica(tmp_path / "b", store=first.store, agent=True)
    try:
        second.objects(*objects)
        assert second.round(135) == "idle"  # the Lease informer has not listed yet
        for t in range(150, 300 + 1, STEP):
            second.objects(*objects)
            second.leases({"cp-1": t, "worker-1": 0})
            assert second.round(t) == "ok"
        assert second.of("finding.resolved") == []
        assert second.of("finding.created") == []
        (after,) = agent_findings(second)
        assert (after["id"], after["status"]) == (finding["id"], "open")
    finally:
        second.close()


def test_while_the_lease_informer_fails_agents_are_unknown(tmp_path: Path) -> None:
    replica = Replica(tmp_path, agent=True)
    try:
        replica.leases({"cp-1": 0, "worker-1": 0, "worker-2": 0})
        replica.core.heartbeats.mark_failed("leases", "forbidden")  # renewals are no longer seen
        for t in range(15, 300 + 1, STEP):
            replica.objects(*node_down(t))
            assert replica.round(t) == "ok"
        (opened,) = replica.of("incident.opened")
        assert (opened["entity"], opened["type"]) == ("/Node//worker-2", "node_down")
        row = replica.store.get_incident(opened["id"])
        assert row is not None
        assert row["cause"]["rule"] == "node_down.no_agent"
        assert "no agent heartbeat to tell which" in row["likely_cause"]
        # Stale renewals would have made every agent silent: no agent-problem finding was written.
        assert agent_findings(replica) == []

        # The Leases are listed again: worker-2's agent is silent, the others report.
        for t in range(315, 360 + 1, STEP):
            replica.objects(*node_down(t))
            replica.leases({"cp-1": t, "worker-1": t, "worker-2": 0})
            assert replica.round(t) == "ok"
        row = replica.store.get_incident(opened["id"])
        assert row is not None
        assert row["cause"]["rule"] == "node_down.unreachable"  # a node row only moves up
        assert replica.of("incident.opened") == [opened]
    finally:
        replica.close()


def test_agent_findings_stay_as_they_are_while_the_lease_informer_fails(tmp_path: Path) -> None:
    replica = Replica(tmp_path, agent=True)
    try:
        objects = [node("cp-1", control_plane=True), node("worker-1")]
        for t in range(15, 120 + 1, STEP):
            replica.objects(*objects)
            replica.leases({"cp-1": t, "worker-1": 0})
            assert replica.round(t) == "ok"
        (finding,) = agent_findings(replica)
        writes = Writes(replica.store)
        replica.controller.store = writes  # type: ignore[assignment]
        replica.core.heartbeats.mark_failed("leases", "forbidden")
        for t in range(135, 300 + 1, STEP):
            replica.objects(*objects)
            assert replica.round(t) == "ok"
        assert "sync_runtime_findings" not in writes.writes
        (after,) = agent_findings(replica)
        assert (after["id"], after["status"]) == (finding["id"], "open")
    finally:
        replica.close()


# ---------------------------------------------------------------- m5: updates kept across failed writes


def incident(n: int, *, state: str = "open", severity: str = "medium") -> Incident:
    return Incident(
        id=f"i_{n:016x}",
        entity_kind="workload",
        entity_key=f"apps/Deployment/shop/w{n}",
        state=state,  # type: ignore[arg-type]
        opened_at=ts(0),
        type="image_pull",
        severity=severity,  # type: ignore[arg-type]
        likely_cause="The image could not be pulled",
        cause=Cause("image_pull.other", None, 0.5),
        resolved_at=ts(600) if state == "resolved" else None,
    )


def test_pending_updates_merge_per_incident_into_the_first_open_and_the_final_state() -> None:
    opened = IncidentUpdate("opened", incident(1))
    pending = _Pending.of(opened)
    pending.add(IncidentUpdate("updated", incident(1, severity="high"), ("severity",)))
    pending.add(IncidentUpdate("updated", incident(1, severity="critical"), ("severity", "affected")))
    resolved = IncidentUpdate("resolved", incident(1, state="resolved", severity="critical"))
    pending.add(resolved)
    assert pending.events() == [opened, resolved]
    assert pending.last.incident.severity == "critical"  # the document stored is the latest
    assert dict(pending.kinds) == {"opened": 1, "updated": 2, "resolved": 1}

    one = IncidentUpdate("updated", incident(2, severity="high"), ("severity", "triggers"))
    assert _Pending.of(one).events() == [one]  # a single update goes out as it was
    merged = _Pending.of(one)
    merged.add(IncidentUpdate("updated", incident(2, severity="critical"), ("affected", "severity")))
    assert merged.events() == [
        IncidentUpdate("updated", incident(2, severity="critical"), ("severity", "triggers", "affected"))
    ]
    reopened = IncidentUpdate("reopened", incident(3))
    back = _Pending.of(IncidentUpdate("resolved", incident(3, state="resolved")))
    back.add(reopened)
    assert back.events() == [reopened]  # the final state is open again


def test_the_pending_cap_drops_open_incidents_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(incidents_module, "MAX_PENDING_INCIDENTS", 2)
    pending = {
        i.id: _Pending.of(IncidentUpdate(kind, i))
        for kind, i in (
            ("resolved", incident(1, state="resolved")),
            ("opened", incident(2)),
            ("opened", incident(3)),
            ("resolved", incident(4, state="resolved")),
        )
    }
    assert list(_cap_pending(pending)) == [incident(1).id, incident(4).id]  # every resolved one kept
    monkeypatch.setattr(incidents_module, "MAX_PENDING_INCIDENTS", 1)
    few = {k: v for k, v in pending.items() if k != incident(3).id and k != incident(4).id}
    assert list(_cap_pending(few)) == [incident(1).id]  # then the oldest go
    assert len(_cap_pending(dict(list(pending.items())[:1]))) == 1  # under the cap: unchanged


def test_a_long_store_outage_loses_no_resolve(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        cluster = s14(replica)
        drive(replica, cluster, 0, 120)
        real = replica.store.save_incidents

        def down(_: Any) -> None:
            raise RuntimeError("store down")

        replica.controller.store = Writes(replica.store)  # type: ignore[assignment]
        replica.controller.store.save_incidents = down  # type: ignore[method-assign]
        opened_before = sample("kubepulse_core_incident_updates_total", kind="opened")
        resolved_before = sample("kubepulse_core_incident_updates_total", kind="resolved")
        assert set(drive(replica, cluster, 135, 300)) == {"error"}  # opens while the store is down
        assert set(drive(replica, cluster, 315, 900, failing=False)) == {"error"}  # and resolves at 900
        assert replica.store.list_incidents(IncidentFilter(), limit=10).items == []
        assert replica.of("incident.opened") == []

        replica.controller.store.save_incidents = real  # type: ignore[method-assign]
        assert drive(replica, cluster, 915, 915, failing=False) == ["ok"]
        (opened,) = replica.of("incident.opened")
        (resolved,) = replica.of("incident.resolved")
        assert (opened["opened_at"], resolved["resolved_at"]) == (ts(135), ts(900))
        (row,) = replica.store.list_incidents(IncidentFilter(), limit=10).items
        assert (row["state"], row["resolved_at"]) == ("resolved", ts(900))
        assert sample("kubepulse_core_incident_updates_total", kind="opened") == opened_before + 1
        assert sample("kubepulse_core_incident_updates_total", kind="resolved") == resolved_before + 1
    finally:
        replica.close()


# ---------------------------------------------------------------- nits: agent-problem findings


def agent_silent_detection(n: int, at_s: float, node_name: str = "worker-1") -> dict[str, Any]:
    return {
        "id": f"d_{n:016x}",
        "ts": ts(at_s),
        "detector": "rules",
        "mode": "baseline",
        "entity_kind": "node",
        "entity": node_name,
        "risk": 0.95,
        "contributing_signals": [
            {"feature": "agent_silent", "entity": node_name, "delta": 1.0, "weight": 1.0}
        ],
        "explanation": f"The agent on {node_name} is silent.",
        "rollout_id": None,
        "step_id": None,
    }


def test_an_agent_problem_finding_follows_the_current_detections(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        objects = [node("cp-1", control_plane=True), node("worker-1")]
        replica.store.add_detections([agent_silent_detection(1, 60)])
        replica.objects(*objects)
        assert replica.round(60) == "ok"
        (finding,) = agent_findings(replica)
        assert finding["evidence"]["detections"] == [agent_silent_detection(1, 60)["id"]]
        replica.store.add_detections([agent_silent_detection(2, 120)])
        assert replica.round(120) == "ok"
        (after,) = agent_findings(replica)
        assert after["id"] == finding["id"]
        assert after["status"] == "open"
        assert after["evidence"]["detections"] == [
            agent_silent_detection(1, 60)["id"],
            agent_silent_detection(2, 120)["id"],
        ]
        assert replica.of("finding.resolved") == []
    finally:
        replica.close()


def stored_agent_finding(replica: Replica) -> dict[str, Any]:
    finding = agent_problem_finding(AgentProblem(node="worker-1", since=ts(0)), ts(0))
    replica.store.sync_runtime_findings(AGENT_PROBLEM_KB_ID, [finding])
    return finding


def test_with_incidents_disabled_the_retention_job_resolves_leftover_agent_findings(tmp_path: Path) -> None:
    replica = Replica(tmp_path, incidents={"enabled": False})
    try:
        finding = stored_agent_finding(replica)
        asyncio.run(asyncio.wait_for(replica.core.run_retention(), timeout=30))
        (row,) = agent_findings(replica)
        assert (row["id"], row["status"]) == (finding["id"], "resolved")
        assert replica.of("finding.resolved") == [
            {"id": finding["id"], "kb_id": AGENT_PROBLEM_KB_ID, "assessment_id": None}
        ]
    finally:
        replica.close()


def test_with_incidents_enabled_the_retention_job_leaves_agent_findings_to_the_loop(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        stored_agent_finding(replica)
        asyncio.run(asyncio.wait_for(replica.core.run_retention(), timeout=30))
        (row,) = agent_findings(replica)
        assert row["status"] == "open"
    finally:
        replica.close()
