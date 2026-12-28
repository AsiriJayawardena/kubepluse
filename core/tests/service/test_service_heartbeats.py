"""Agent heartbeats: Lease age -> reporting / silent / missing, and silent transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from kubepulse.service.heartbeats import HeartbeatTracker, parse_time

T0 = datetime(2026, 12, 13, 10, 0, 0, tzinfo=UTC).timestamp()


def lease(
    node: str,
    renew: str | None,
    *,
    name: str | None = None,
    duration: Any = 30,  # 3 x the 10 s interval the tests' tracker is configured with
    annotation: Any = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {"holderIdentity": node, "leaseDurationSeconds": duration}
    if duration is None:
        del spec["leaseDurationSeconds"]
    if renew is not None:
        spec["renewTime"] = renew
    metadata: dict[str, Any] = {"name": name or f"kubepulse-agent-{node}", "namespace": "kubepulse-agent"}
    if annotation is not None:
        metadata["annotations"] = {"kubepulse.example.io/heartbeat-seconds": annotation}
    return {"metadata": metadata, "spec": spec}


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


def _status_at(tracker_lease: dict[str, Any], age: float, configured: int = 10) -> str:
    tracker = HeartbeatTracker(configured, clock=lambda: T0 + age)
    tracker.replace("leases", [tracker_lease])
    return tracker.status("w-1").state


def test_lease_duration_of_a_scaled_interval_sets_the_threshold() -> None:
    scaled = lease("w-1", "2026-12-13T10:00:00Z", duration=168)  # a 56 s interval
    assert _status_at(scaled, 60) == "reporting"  # a fixed 3 x 10 s would call this silent
    assert _status_at(scaled, 168) == "reporting"
    assert _status_at(scaled, 170) == "silent"
    tracker = HeartbeatTracker(10, clock=lambda: T0 + 60)
    tracker.replace("leases", [scaled])
    assert tracker.status("w-1").threshold_seconds == 168
    assert tracker.status("nope").threshold_seconds is None


def test_threshold_follows_each_renewal() -> None:
    now = [T0 + 40]
    tracker = HeartbeatTracker(10, clock=lambda: now[0])
    tracker.replace("leases", [lease("w-1", "2026-12-13T10:00:00Z")])
    assert tracker.status("w-1").state == "silent"
    tracker.apply("leases", "MODIFIED", lease("w-1", "2026-12-13T10:00:35Z", duration=168))
    now[0] = T0 + 150
    assert tracker.status("w-1").state == "reporting"


def test_annotation_is_used_without_a_lease_duration() -> None:
    scaled = lease("w-1", "2026-12-13T10:00:00Z", duration=None, annotation="56")
    assert _status_at(scaled, 60) == "reporting"
    assert _status_at(scaled, 170) == "silent"


def test_config_is_the_last_fallback() -> None:
    bare = lease("w-1", "2026-12-13T10:00:00Z", duration=None)
    assert _status_at(bare, 25) == "reporting"
    assert _status_at(bare, 35) == "silent"
    assert _status_at(bare, 55, configured=20) == "reporting"


def test_garbage_values_are_ignored() -> None:
    for duration in (0, 2, 901, -5, 1.5, True, "abc", "", None, [], {}):
        bad = lease("w-1", "2026-12-13T10:00:00Z", duration=duration)
        assert _status_at(bad, 25) == "reporting", duration
        assert _status_at(bad, 35) == "silent", duration  # the configured 30 s applies
    for annotation in ("0", "301", "abc", "-1", 5.5, True, [], {}):
        bad = lease("w-1", "2026-12-13T10:00:00Z", duration=None, annotation=annotation)
        assert _status_at(bad, 35) == "silent", annotation
    # A bad duration still lets a good annotation through.
    mixed = lease("w-1", "2026-12-13T10:00:00Z", duration=2, annotation="56")
    assert _status_at(mixed, 60) == "reporting"


def test_summary_exposes_the_largest_threshold() -> None:
    from kubepulse.service.heartbeats import SILENCE_THRESHOLD

    tracker = HeartbeatTracker(10, clock=lambda: T0 + 5)
    tracker.replace(
        "leases",
        [lease("a", "2026-12-13T10:00:00Z"), lease("b", "2026-12-13T10:00:00Z", duration=336)],
    )
    tracker.summary(["a", "b"])
    assert SILENCE_THRESHOLD._value.get() == 336


# ---------------------------------------------------------------- the API server away


def outage_tracker(now: list[float], *leases: dict[str, Any]) -> HeartbeatTracker:
    """In contact every 2 s (the leader-election rounds) until T0 + 2; the Leases last renewed at T0."""
    tracker = HeartbeatTracker(10, clock=lambda: now[0])
    for at in (-4.0, -2.0, 0.0, 2.0):
        now[0] = T0 + at
        tracker.contact()
    tracker.replace("leases", list(leases) or [lease("w-1", "2026-12-13T10:00:00Z")])
    return tracker


def test_an_api_server_restart_does_not_make_the_agents_silent() -> None:
    """Seen on kind 2026-12-26: `kubeadm upgrade apply` takes the only API server away for about 40 s. No
    agent can renew then, so when it answers again every Lease is old, and all four nodes were reported."""
    now = [T0]
    tracker = outage_tracker(now)
    tracker.evaluate(["w-1"])
    now[0] = T0 + 40  # still away: nobody can tell
    assert (tracker.status("w-1").state, tracker.evaluate(["w-1"])) == ("reporting", [])
    now[0] = T0 + 42
    tracker.contact()  # back; the agents have not renewed yet
    status = tracker.status("w-1")
    assert (status.state, status.age_seconds, status.silent_since) == ("reporting", 42.0, None)
    tracker.apply("leases", "MODIFIED", lease("w-1", "2026-12-13T10:00:45Z"))
    now[0] = T0 + 70
    tracker.contact()
    assert tracker.status("w-1").state == "reporting"


def test_since_when_the_api_server_has_not_answered() -> None:
    now = [T0]
    assert HeartbeatTracker(10, clock=lambda: now[0]).unanswered_since(15) is None  # core never asked
    tracker = outage_tracker(now)  # last answer at T0 + 2
    now[0] = T0 + 17
    assert tracker.unanswered_since(15) is None
    now[0] = T0 + 18
    assert tracker.unanswered_since(15) == T0 + 2
    tracker.contact()
    assert tracker.unanswered_since(15) is None


def test_an_agent_that_does_not_come_back_after_the_restart_is_silent_later() -> None:
    now = [T0]
    tracker = outage_tracker(now)
    for t in range(42, 80, 2):  # away from T0 + 2 to T0 + 42: 40 s that do not count
        now[0] = T0 + t
        tracker.contact()
        state = tracker.status("w-1").state
        assert state == ("silent" if t > 70 else "reporting"), t
    assert tracker.status("w-1").silent_since == T0 + 70


def test_an_agent_silent_before_the_restart_stays_silent() -> None:
    now = [T0]
    tracker = outage_tracker(now, lease("w-1", "2026-12-13T09:59:00Z"))
    for t in (2, 20, 40):
        now[0] = T0 + t
        assert (tracker.status("w-1").state, tracker.status("w-1").silent_since) == ("silent", T0 - 30)
    now[0] = T0 + 42
    tracker.contact()
    assert (tracker.status("w-1").state, tracker.status("w-1").silent_since) == ("silent", T0 - 30)


def test_a_short_gap_between_rounds_is_not_an_outage() -> None:
    now = [T0]
    tracker = outage_tracker(now)
    for t in (7, 12, 17, 22, 27, 32):  # rounds 5 s apart: a slow API server, still answering
        now[0] = T0 + t
        tracker.contact()
    assert tracker.status("w-1").state == "silent"


def test_without_leader_election_the_age_alone_decides() -> None:
    assert _status_at(lease("w-1", "2026-12-13T10:00:00Z"), 31) == "silent"
