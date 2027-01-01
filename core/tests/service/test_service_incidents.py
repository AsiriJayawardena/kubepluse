"""The incident controller (`service/incidents.py`; data-formats §9 "Core"; api.md "Incidents").

A real `CoreService` over the fake API server and a SQLite store; the cluster cache is fed
recorded-style objects (`incidentfixtures`) and the controller evaluates every 15 s on a fake clock.
Covered:

- S14 replay: an image change, then ImagePullBackOff, opens one `image_pull` incident linked to the
  change; `incident.opened` reaches the SSE buffer; the API detail shows the linked change and a
  rollback proposal (back to the old image, guarded by a test op) that nothing applies;
- S15 replay: node NotReady plus a silent agent opens one `node_down` incident with its pods rolled
  up, and resolves after the quiet period;
- an agent silent on a Ready node is a finding (`kubepulse-agent-silent`), never an incident, and
  the finding resolves when the agent reports again;
- a leader change restores the open incident: no early resolve (last_signal_at is kept fresh), no
  second incident while the signal holds;
- `incidents.enabled: false` runs nothing;
- a store error inside `latest_change` is counted and links nothing; the incident still opens;
- a failed store write keeps the updates, and their events are sent once they are stored;
- a failed restore evaluates nothing until the restore succeeds;
- the evaluation time never goes backwards when the clock does.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from incidentcore import LW, Replica, sample
from incidentfixtures import (
    BACKOFF_PULL,
    NOT_FOUND,
    NOT_READY_UNKNOWN,
    REGISTRY,
    at,
    deployment,
    image_change,
    node,
    pod,
    ts,
)
from kubepulse.incidents import Inputs
from kubepulse.service.crds import GROUP, NODE_REPORTS
from kubepulse.service.discovery import ApiResource
from kubepulse.service.incidents import agent_state
from kubepulse.store.repo import ChangeFilter, FindingFilter, IncidentFilter

DEPLOY = "apps/Deployment/s14/s14-web"
NEW_HASH = "7f4b8c9d6"
STEP = 15


def old_pods() -> list[dict[str, Any]]:
    return [pod(f"s14-web-6c8d9f7b5-{s}") for s in ("aaaaa", "bbbbb", "ccccc")]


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


def fixed_pod() -> dict[str, Any]:
    return pod(f"s14-web-{NEW_HASH}-xxxxx", template_hash=NEW_HASH, image=f"{REGISTRY}/s14-web:v2")


def s14(replica: Replica) -> tuple[Any, Callable[..., None]]:
    """`kubectl set image` at T0 (recorded in the journal); the new pod cannot pull from t = 15."""
    change, new_deployment = image_change("v2", at_s=0)
    replica.changes([change])

    def cluster(t: float, failing: bool = True) -> None:
        new = bad_pod(t) if failing else fixed_pod()
        pods = old_pods() if t < 10 else [*old_pods(), new]
        replica.objects(new_deployment, node("worker-1"), *pods)

    return change, cluster


def drive(replica: Replica, cluster: Callable[..., None], start: int, end: int, **kw: Any) -> None:
    for t in range(start, end + 1, STEP):
        cluster(t, **kw)
        assert replica.round(t) == "ok"


@pytest.fixture
def replica(tmp_path: Path) -> Any:
    r = Replica(tmp_path / "a")
    yield r
    r.close()


# ---------------------------------------------------------------- S14


def test_s14_image_change_then_image_pull_backoff_opens_one_linked_incident(tmp_path: Path) -> None:
    replica = Replica(tmp_path, record=False)  # the real publish: events land in the SSE buffer
    try:
        change, cluster = s14(replica)
        opened_before = sample("kubepulse_core_incident_updates_total", kind="opened")
        drive(replica, cluster, 0, 120)
        assert replica.store.list_incidents(_all(), limit=10).items == []  # held < openAfterSeconds
        drive(replica, cluster, 135, 300)

        (item,) = replica.store.list_incidents(_all(), limit=10).items
        assert item["entity"] == {"kind": "workload", "key": DEPLOY}
        assert item["state"] == "open"
        assert item["opened_at"] == ts(135)  # first seen at 15, held for openAfterSeconds
        assert item["type"] == "image_pull"
        assert item["cause"] == {"rule": "image_pull.not_found", "change_id": change.id, "confidence": 0.9}
        assert item["linked_changes"][0] == change.id
        assert item["severity"] == "medium"  # the old ReplicaSet keeps all 3 replicas available
        assert item["last_signal_at"] == ts(300)  # refreshed by every evaluation
        assert sample("kubepulse_core_incidents_open", type="image_pull") == 1
        assert sample("kubepulse_core_incident_updates_total", kind="opened") == opened_before + 1

        # SSE: exactly one incident.opened, ids and names only.
        buffered = [e for e in replica.core.broadcaster.replay("other-0") if e.type == "incident.opened"]
        assert [dict(e.data) for e in buffered] == [
            {
                "id": item["id"],
                "entity_kind": "workload",
                "entity": DEPLOY,
                "type": "image_pull",
                "severity": "medium",
                "during_maintenance": False,
                "opened_at": ts(135),
                "reopened": False,
            }
        ]

        # API: the detail shows the linked change and a rollback proposal back to v1.
        with replica.client() as client:
            detail = client.get(f"/api/v1/incidents/{item['id']}")
        assert detail.status_code == 200
        body = detail.json()
        assert {t["kind"] for t in body["triggers"]} == {"reason"}  # no Events store yet
        first = body["changes"][0]
        assert first["id"] == change.id
        assert first["likely_trigger"] is True
        assert first["summary"] == list(change.summary)
        rollback = first["rollback"]
        assert rollback["possible"] is True
        assert rollback["reason"] is None
        assert rollback["patch"] == {
            "format": "json-patch",
            "target": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "s14", "name": "s14-web"},
            "body": [
                {
                    "op": "test",
                    "path": "/spec/template/spec/containers/0/image",
                    "value": f"{REGISTRY}/s14-web:v2",
                },
                {
                    "op": "replace",
                    "path": "/spec/template/spec/containers/0/image",
                    "value": f"{REGISTRY}/s14-web:v1",
                },
            ],
        }
        assert body["missing_changes"] == []
        kinds = [i["kind"] for i in body["timeline"]]
        assert kinds[0] == "change"
        assert {"opened", "trigger"} <= set(kinds)
        # Nothing was applied: the controller and the API made no API-server request at all.
        assert not replica.core.kube.requests  # type: ignore[attr-defined]
    finally:
        replica.close()


def _all() -> IncidentFilter:
    return IncidentFilter()


def test_s14_recovery_resolves_after_the_quiet_period(replica: Replica) -> None:
    _, cluster = s14(replica)
    drive(replica, cluster, 0, 300)
    drive(replica, cluster, 315, 885, failing=False)
    assert replica.of("incident.resolved") == []
    drive(replica, cluster, 900, 900, failing=False)  # resolveAfterMinutes after the last signal (300)
    (resolved,) = replica.of("incident.resolved")
    (item,) = replica.store.list_incidents(_all(), limit=10).items
    assert item["state"] == "resolved"
    assert item["resolved_at"] == ts(900)
    assert resolved == {
        "id": item["id"],
        "entity_kind": "workload",
        "entity": DEPLOY,
        "type": "image_pull",
        "severity": "medium",
        "during_maintenance": False,
        "resolved_at": ts(900),
    }
    assert sample("kubepulse_core_incidents_open", type="image_pull") == 0


# ---------------------------------------------------------------- S15


def s15_objects(t: float, *, restore_at: int = 600) -> list[dict[str, Any]]:
    down = 45 <= t < restore_at
    worker2 = node(
        "worker-2",
        ready="Unknown" if down else "True",
        since=ts(45) if down else ts(restore_at if t >= restore_at else -86400),
        **(NOT_READY_UNKNOWN if down else {}),
    )
    return [
        node("cp-1", control_plane=True),
        node("worker-1"),
        worker2,
        deployment("web", "s15", replicas=2, available=1 if down else 2),
        pod("web-6d5f8c7b9-aaaaa", namespace="s15", owner="web", template_hash="6d5f8c7b9", node="worker-1"),
        pod(
            "web-6d5f8c7b9-bbbbb",
            namespace="s15",
            owner="web",
            template_hash="6d5f8c7b9",
            node="worker-2",
            ready=not down,
            ready_since=ts(45) if down else None,
        ),
        pod(
            "kube-proxy-k2x9z",
            namespace="kube-system",
            owner="kube-proxy",
            owner_kind="DaemonSet",
            node="worker-2",
            ready=not down,
            ready_since=ts(45) if down else None,
        ),
    ]


def test_s15_node_down_with_a_silent_agent_opens_one_node_incident_with_its_pods(replica: Replica) -> None:
    restore_at = 600
    for t in range(15, 1500 + 1, STEP):
        replica.objects(*s15_objects(t, restore_at=restore_at))
        # The agents on cp-1 and worker-1 renew every round; worker-2's stops at 0 while it is down.
        silent = 30 <= t < restore_at
        replica.leases({"cp-1": t, "worker-1": t, "worker-2": 0 if silent else t})
        assert replica.round(t) == "ok"
    opened = replica.of("incident.opened")
    assert [(o["entity_kind"], o["entity"], o["type"]) for o in opened] == [
        ("node", "/Node//worker-2", "node_down")
    ]
    assert opened[0]["opened_at"] == ts(150)  # silent since 30 (0 + 3 x heartbeatSeconds), held 120 s
    (item,) = replica.store.list_incidents(_all(), limit=10).items
    assert item["cause"]["rule"] == "node_down.unreachable"
    assert item["severity"] == "high"
    assert item["affected"]["nodes"] == ["worker-2"]
    assert item["affected"]["pod_keys"] == [
        "/Pod/kube-system/kube-proxy-k2x9z",
        "/Pod/s15/web-6d5f8c7b9-bbbbb",
    ]
    assert item["affected"]["workloads"] == [
        "apps/DaemonSet/kube-system/kube-proxy",
        "apps/Deployment/s15/web",
    ]
    (resolved,) = replica.of("incident.resolved")
    assert resolved["id"] == item["id"]
    assert item["state"] == "resolved"
    # A down node is an incident, not an agent problem.
    assert (
        replica.store.list_findings(
            FindingFilter(kb_id="kubepulse-agent-silent", status=None), limit=10
        ).items
        == []
    )


def test_a_silent_agent_is_silent_since_its_own_lease_threshold(replica: Replica) -> None:
    """Large-cluster mode: worker-2's agent beats every 56 s, so its Lease states 168 s, while
    `agent.heartbeatSeconds` (10) gives 30. Its agent is silent from renewal + 168 s, not + 30 s
    (`AgentStatus.threshold_seconds`), so the AgentSilent signal starts at 168."""
    assert agent_state(replica.core.heartbeats, "worker-2", at(0).timestamp()) == ("missing", None)
    for t in range(15, 300 + 1, STEP):
        replica.objects(*s15_objects(t, restore_at=10**6))
        replica.leases({"cp-1": t, "worker-1": t, "worker-2": 0}, durations={"worker-2": 168})
        assert replica.round(t) == "ok"
        expected = ("reporting", None) if t <= 168 else ("silent", ts(168))
        assert agent_state(replica.core.heartbeats, "worker-2", at(t).timestamp()) == expected
    (item,) = replica.store.list_incidents(_all(), limit=10).items
    assert item["entity"]["key"] == "/Node//worker-2"
    assert item["cause"]["rule"] == "node_down.unreachable"  # once the agent fell silent too
    stored = replica.store.get_incident(item["id"])
    assert stored is not None
    silent = [t for t in stored["triggers"] if t["ref"] == "agent_silent:/Node//worker-2"]
    assert [t["ts"] for t in silent] == [ts(168)]


def test_an_agent_silent_on_a_ready_node_is_a_finding_that_resolves_when_it_reports(replica: Replica) -> None:
    objects = [node("cp-1", control_plane=True), node("worker-1")]
    for t in range(15, 300 + 1, STEP):
        replica.objects(*objects)
        replica.leases({"cp-1": t, "worker-1": 0 if t < 200 else t})
        assert replica.round(t) == "ok"
    assert replica.of("incident.opened") == []
    findings = replica.store.list_findings(
        FindingFilter(kb_id="kubepulse-agent-silent", status=None), limit=10
    ).items
    (finding,) = findings
    assert finding["object"] == {"apiVersion": "v1", "kind": "Node", "namespace": None, "name": "worker-1"}
    assert finding["phase"] == "runtime"
    assert finding["assessment_id"] is None
    assert finding["evidence"]["since"] == ts(30)
    assert finding["status"] == "resolved"  # the agent reported again at 200
    created, resolved = replica.of("finding.created"), replica.of("finding.resolved")
    assert [c["id"] for c in created] == [finding["id"]] == [r["id"] for r in resolved]
    assert replica.controller.report()["agent_problems"] == 0


# ---------------------------------------------------------------- leader change


def test_a_leader_change_restores_the_incident_without_an_early_resolve(tmp_path: Path) -> None:
    first = Replica(tmp_path / "a")
    _, cluster = s14(first)
    drive(first, cluster, 0, 900)
    (item,) = first.store.list_incidents(_all(), limit=10).items
    assert item["last_signal_at"] == ts(900)  # stored every round, not only on open
    first.close()

    # A new leader on another replica: the pod was fixed during the hand-over.
    second = Replica(tmp_path / "b", store=first.store)
    _, cluster2 = s14(second)
    for t in range(915, 1485 + 1, STEP):
        cluster2(t, False)
        assert second.round(t) == "ok"
    # A restore with the stale opening time (135) would have resolved it at 915.
    assert second.of("incident.resolved") == []
    assert second.of("incident.opened") == []
    cluster2(1500, False)
    assert second.round(1500) == "ok"
    (resolved,) = second.of("incident.resolved")
    assert resolved["id"] == item["id"]
    assert resolved["resolved_at"] == ts(1500)
    second.close()


def test_a_new_term_with_the_signal_still_active_continues_the_same_incident(replica: Replica) -> None:
    _, cluster = s14(replica)
    drive(replica, cluster, 0, 300)
    (opened,) = replica.of("incident.opened")
    replica.start_term()
    drive(replica, cluster, 315, 600)
    assert replica.of("incident.opened") == [opened]  # no second incident after the restore
    items = replica.store.list_incidents(_all(), limit=10).items
    assert [i["id"] for i in items] == [opened["id"]]
    assert items[0]["last_signal_at"] == ts(600)


def test_a_failed_restore_evaluates_nothing_until_it_succeeds(replica: Replica) -> None:
    _, cluster = s14(replica)
    drive(replica, cluster, 0, 300)
    (opened,) = replica.of("incident.opened")
    replica.start_term()
    real = replica.store.incidents_for_restore
    calls = {"n": 0}

    def broken(**kw: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("store down")
        return real(**kw)

    replica.controller.store = _Proxy(replica.store, incidents_for_restore=broken)
    cluster(315)
    assert replica.round(315) == "error"
    assert replica.controller.report()["errors"] == {"restore": "RuntimeError"}
    drive(replica, cluster, 330, 360)
    assert calls["n"] == 2  # restored once per term, after the failure
    assert replica.of("incident.opened") == [opened]


# ---------------------------------------------------------------- configuration and robustness


def test_incidents_disabled_runs_nothing(tmp_path: Path) -> None:
    replica = Replica(tmp_path, incidents={"enabled": False})
    try:
        assert replica.controller.enabled is False
        asyncio.run(asyncio.wait_for(replica.controller.run(), timeout=1.0))  # returns at once

        async def leader_tasks() -> list[str]:
            await replica.core._start_leading()
            names = [t.get_name() for t in replica.core._leader_tasks]
            await replica.core._stop_leading()
            return names

        assert "incident-controller" not in asyncio.run(leader_tasks())
        assert replica.controller.report()["evaluations"] == 0
        assert replica.store.list_incidents(_all(), limit=10).items == []
    finally:
        replica.close()


def test_the_leader_runs_the_incident_controller_when_enabled(replica: Replica) -> None:
    async def leader_tasks() -> list[str]:
        await replica.core._start_leading()
        names = [t.get_name() for t in replica.core._leader_tasks]
        await replica.core._stop_leading()
        return names

    assert "incident-controller" in asyncio.run(leader_tasks())


class _Proxy:
    """The real store with some methods replaced."""

    def __init__(self, store: Any, **overrides: Callable[..., Any]) -> None:
        self._store = store
        self._overrides = overrides

    def __getattr__(self, name: str) -> Any:
        return self._overrides.get(name) or getattr(self._store, name)


def test_a_store_error_in_latest_change_links_nothing_and_is_counted(replica: Replica) -> None:
    change, cluster = s14(replica)
    real = replica.store.list_changes

    def list_changes(flt: ChangeFilter, **kw: Any) -> Any:
        if flt.object_key is not None:
            raise RuntimeError("store down")
        return real(flt, **kw)

    replica.controller.store = _Proxy(replica.store, list_changes=list_changes)
    errors_before = sample("kubepulse_core_incident_errors_total", stage="latest_change")
    drive(replica, cluster, 0, 135)
    (opened,) = replica.of("incident.opened")
    assert sample("kubepulse_core_incident_errors_total", stage="latest_change") == errors_before + 1
    assert replica.controller.report()["errors"] == {"latest_change": "RuntimeError"}
    # The lookback window still links the image change.
    assert replica.store.get_incident(opened["id"])["linked_changes"] == [change.id]


def test_a_failed_store_write_keeps_the_updates_and_announces_them_once_stored(replica: Replica) -> None:
    _, cluster = s14(replica)
    drive(replica, cluster, 0, 120)
    real = replica.store.save_incidents
    replica.controller.store = _Proxy(replica.store, save_incidents=_raises(RuntimeError("store down")))
    cluster(135)
    assert replica.round(135) == "error"
    assert replica.of("incident.opened") == []
    assert replica.controller.report()["errors"] == {"store": "RuntimeError"}
    replica.controller.store = _Proxy(replica.store, save_incidents=real)
    cluster(150)
    assert replica.round(150) == "ok"
    (opened,) = replica.of("incident.opened")
    assert opened["opened_at"] == ts(135)
    assert replica.store.get_incident(opened["id"]) is not None


def _raises(exc: Exception) -> Callable[..., Any]:
    def call(*_: Any, **__: Any) -> Any:
        raise exc

    return call


def test_five_failed_evaluations_report_the_loop_as_failing(replica: Replica) -> None:
    replica.objects(node("worker-1"))
    replica.controller.store = _Proxy(replica.store, incidents_for_restore=_raises(RuntimeError("down")))
    for i in range(5):
        assert replica.round(15 * (i + 1)) == "error"
    assert replica.controller.failing
    assert "incidents" in replica.core.loop_health()["failing"]
    assert replica.core.loop_health()["stopped"] == []


def test_the_cache_must_sync_before_the_first_evaluation(replica: Replica) -> None:
    replica.core.cache.discovered = False
    assert replica.round(15) == "idle"
    assert replica.controller.report()["evaluations"] == 0


def test_an_ntp_step_back_is_clamped_and_never_stalls_the_loop(replica: Replica) -> None:
    """Review m5: `IncidentEngine.evaluate` raises when time goes backwards; the controller passes
    `max(clock, last evaluation)`, so a clock stepped back keeps the loop and the incident going."""
    _, cluster = s14(replica)
    engine = replica.controller._term.engine
    seen: list[str] = []
    real = engine.evaluate

    def spy(now: Any, inputs: Any) -> Any:
        seen.append(now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return real(now, inputs)

    engine.evaluate = spy  # type: ignore[method-assign]
    drive(replica, cluster, 0, 300)
    (opened,) = replica.of("incident.opened")
    with pytest.raises(ValueError, match="backwards"):
        real(ts(0), Inputs())  # the engine itself refuses a step back
    # NTP steps the clock back 10 minutes, then it advances again from there.
    for t in range(-300, 315, STEP):
        cluster(300)  # the pod still fails
        assert replica.round(t) == "ok"
    assert replica.controller.report()["consecutive_failures"] == 0
    assert seen[-41:] == [ts(300)] * 41  # clamped to the last evaluation, never earlier
    assert seen == sorted(seen)
    for t in range(315, 400, STEP):  # the clock passes the last evaluation: real time again
        cluster(t)
        assert replica.round(t) == "ok"
    assert seen[-1] == ts(390)
    assert replica.of("incident.opened") == [opened]  # no second incident, no early resolve
    assert replica.of("incident.resolved") == []
    assert replica.store.get_incident(opened["id"])["last_signal_at"] == ts(390)  # type: ignore[index]


def test_readyz_reports_the_incident_loop(replica: Replica) -> None:
    replica.objects(node("worker-1"))
    assert replica.round(15) == "ok"
    with replica.client() as client:
        checks = client.get("/readyz").json()["checks"]
    assert checks["incidents"]["enabled"] is True
    assert checks["incidents"]["last_result"] == "ok"
    assert checks["incidents"]["evaluations"] == 1
    assert "incidents" not in checks["loops"]["failing"]


# ---------------------------------------------------------------- late detections (§5 "Late windows")


def test_late_detections_open_an_incident_whose_signal_starts_at_the_window(replica: Replica) -> None:
    """Windows 300-540 were skipped while the metrics store was unreachable and scored at 900: the
    controller reads them by `evaluated_at` (their `ts` is long past its detection window) and the
    incident's detection trigger is stamped with the earliest window, not the evaluation."""
    replica.objects(node("worker-1"), node("worker-2"))
    replica.store.add_detections(
        [
            {
                "id": f"d_{0x300 + k:016x}",
                "ts": ts(300 + 60 * k),
                "detector": "rules",
                "mode": "baseline",
                "entity_kind": "node",
                "entity": "worker-1",
                "risk": 0.8,
                "contributing_signals": [
                    {"feature": "cpu_saturation", "entity": "worker-1", "delta": 0.4, "weight": 1.0}
                ],
                "explanation": "cpu_saturation is 0.98 (rule > 0.95)",
                "rollout_id": None,
                "step_id": None,
                "evaluated_at": ts(900),
                "late": True,
            }
            for k in range(5)
        ]
    )
    assert replica.round(900) == "ok"
    (opened,) = replica.of("incident.opened")
    stored = replica.store.get_incident(opened["id"])
    assert stored is not None
    assert stored["opened_at"] == ts(900)
    assert [(t["ref"], t["ts"]) for t in stored["triggers"] if t["kind"] == "detection"] == [
        (f"d_{0x300:016x}", ts(300))
    ]


def test_the_last_log_of_a_crashing_pod_is_stored_and_shown_but_not_listed(replica: Replica) -> None:
    """ADR-0014: NodeReport -> incident -> store -> `GET /incidents/{id}`."""
    name = "s14-web-5d4f8c7b96-a1aaa"
    line = {"level": "error", "text": "password authentication failed for user <*>"}
    entry = {"container": "web", "at": ts(10), "lines": [line]}
    cache = replica.core.cache
    cache.register(ApiResource(GROUP, "v1alpha1", "nodereports", "NodeReport", False, LW))
    report = {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "NodeReport",
        "metadata": {"name": "worker-1"},
        "status": {"logTemplates": {"beforeRestart": [{**entry, "namespace": "s14", "pod": name}]}},
    }
    cache.replace(NODE_REPORTS.name, [report])
    replica.start_term()
    for t in range(15, 200, 15):
        crashing = pod(
            name,
            template_hash="5d4f8c7b96",
            ready=False,
            waiting=("CrashLoopBackOff", "back-off 40s restarting failed container=web"),
            last=("Error", 1, ts(t - 5)),
            restarts=3,
        )
        replica.objects(crashing, node("worker-1"))
        replica.round(t)
    client = replica.client()
    (listed,) = client.get("/api/v1/incidents").json()["items"]
    assert "last_logs" not in listed
    shown = client.get(f"/api/v1/incidents/{listed['id']}").json()
    assert shown["last_logs"] == [{**entry, "pod": f"/Pod/s14/{name}"}]
    assert "password" not in str(replica.events)  # announcements carry no evidence
