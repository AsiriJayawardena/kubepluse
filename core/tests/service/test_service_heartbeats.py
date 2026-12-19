"""Agent heartbeats: Lease age -> reporting / silent / missing, and silent transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from kubepulse.service.heartbeats import HeartbeatTracker, parse_time

T0 = datetime(2026, 12, 13, 10, 0, 0, tzinfo=UTC).timestamp()


def lease(node: str, renew: str | None, *, name: str | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"holderIdentity": node, "leaseDurationSeconds": 40}
    if renew is not None:
        spec["renewTime"] = renew
    return {
        "metadata": {"name": name or f"kubepulse-agent-{node}", "namespace": "kubepulse-agent"},
        "spec": spec,
    }


def test_parse_time_handles_micro_time() -> None:
    assert parse_time("2026-12-13T10:00:00.000000Z") == T0
    assert parse_time("2026-12-13T10:00:00Z") == T0
    assert parse_time("not a time") is None
    assert parse_time(None) is None


def test_states_from_lease_age() -> None:
    now = [T0 + 25.0]
    tracker = HeartbeatTracker(10, clock=lambda: now[0])
    tracker.replace(
        "leases",
        [
            lease("w-1", "2026-12-13T10:00:20.000000Z"),  # 5 s old
            lease("w-2", "2026-12-13T09:59:50.000000Z"),  # 35 s old > 3 x 10 s
            lease("w-3", None),  # never renewed: ignored
            lease("x", "2026-12-13T10:00:20Z", name="some-other-lease"),
        ],
    )
    assert tracker.status("w-1").state == "reporting"
    assert tracker.status("w-2").state == "silent"
    assert tracker.status("w-3").state == "missing"
    assert tracker.status("cp-1").state == "missing"
    assert tracker.summary(["w-1", "w-2", "w-3"]) == {"reporting": 1, "silent": 1, "missing": 1}


def test_transitions_after_first_evaluation() -> None:
    now = [T0]
    tracker = HeartbeatTracker(10, clock=lambda: now[0])
    tracker.replace("leases", [lease("w-1", "2026-12-13T10:00:00Z")])
    assert tracker.evaluate(["w-1"]) == []  # first call records state only
    now[0] += 31
    silent = tracker.evaluate(["w-1"])
    assert [(t.node, t.state, t.previous) for t in silent] == [("w-1", "silent", "reporting")]
    tracker.apply("leases", "MODIFIED", lease("w-1", "2026-12-13T10:00:31Z"))
    back = tracker.evaluate(["w-1"])
    assert [(t.node, t.state, t.previous) for t in back] == [("w-1", "reporting", "silent")]
    tracker.apply("leases", "DELETED", lease("w-1", "2026-12-13T10:00:31Z"))
    assert tracker.evaluate(["w-1"]) == []  # reporting -> missing is not a silent transition
