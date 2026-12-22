"""Late detections in the incident library (data-formats §9 "Signals"; §5 "Late windows").

A window skipped while the metrics store was unreachable is scored once the store is back, so its
detection arrives with an old `ts` and a recent `evaluated_at`. It is a signal for two windows after
it was scored, and it starts at its `ts`, the window's time; a track that gains several late
detections at once starts at the earliest, whatever their ids.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from incidentfixtures import at, node, node_state, ts
from kubepulse.incidents import DetectionRecord, IncidentEngine, Inputs, detection_from_dict
from kubepulse.incidents.signals import detection_observation

NOW = 900  # seconds after the fixtures' origin: when core scored the late windows
ACTIVE = timedelta(seconds=2 * 60)  # two windows of 60 s


def late(window: int, ref: str, *, evaluated: int = NOW, is_late: bool = True) -> DetectionRecord:
    doc: dict[str, Any] = {
        "id": ref,
        "ts": ts(window),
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
        "evaluated_at": ts(evaluated),
        "late": is_late,
    }
    return detection_from_dict(doc)


def nodes() -> list[Any]:
    return [node_state(node("worker-1")), node_state(node("worker-2"))]


def test_a_late_detection_is_active_from_when_it_was_scored_and_starts_at_its_window() -> None:
    old = late(300, "d_a")
    observation = detection_observation(old, at(NOW + 30), threshold=0.6, active=ACTIVE)
    assert observation is not None
    assert observation.since == at(300)  # the window's time, not when it was scored
    on_time = late(300, "d_b", is_late=False)  # the same old window, scored on time: long inactive
    assert detection_observation(on_time, at(NOW + 30), threshold=0.6, active=ACTIVE) is None
    stale = late(300, "d_c", evaluated=NOW - 200)  # scored late, but more than two windows ago
    assert detection_observation(stale, at(NOW), threshold=0.6, active=ACTIVE) is None


def test_late_detections_open_an_incident_whose_signal_starts_at_the_earliest_window() -> None:
    # Five late windows, 300 to 540, scored together at 900. The ids sort newest first, so the
    # first by id is the latest window: the trigger must still be the earliest one.
    detections = [late(300 + 60 * k, f"d_{9 - k}") for k in range(5)]
    result = IncidentEngine().evaluate(at(NOW), Inputs(nodes=nodes(), detections=detections))
    (update,) = result.updates
    assert update.kind == "opened"
    incident = update.incident
    assert incident.entity_key == "/Node//worker-1"
    assert incident.opened_at == ts(NOW)  # the evaluation that opened it
    (trigger,) = [t for t in incident.triggers if t.kind == "detection"]
    assert (trigger.ref, trigger.ts) == ("d_9", ts(300))  # one trigger per episode, at its window


def test_the_same_old_windows_scored_on_time_open_nothing_now() -> None:
    detections = [late(300 + 60 * k, f"d_{k}", is_late=False) for k in range(5)]
    assert IncidentEngine().evaluate(at(NOW), Inputs(nodes=nodes(), detections=detections)).updates == ()


def test_a_late_window_joins_an_open_incident_without_moving_its_trigger_later() -> None:
    engine = IncidentEngine()
    first = engine.evaluate(at(600), Inputs(nodes=nodes(), detections=[late(600, "d_live", is_late=False)]))
    (opened,) = first.updates
    assert [t.ts for t in opened.incident.triggers if t.kind == "detection"] == [ts(600)]
    # Windows 420 and 480 were skipped and are scored late at 615, while the live episode goes on.
    result = engine.evaluate(
        at(615),
        Inputs(
            nodes=nodes(),
            detections=[
                late(600, "d_live", is_late=False),
                late(420, "d_late_1", evaluated=615),
                late(480, "d_late_2", evaluated=615),
            ],
        ),
    )
    live = result.open[0] if result.open else None
    assert live is not None
    assert live.id == opened.incident.id  # merged into the open incident, never a second one
    assert [t.ts for t in live.triggers if t.kind == "detection"] == [ts(600)]  # the episode's trigger stays
