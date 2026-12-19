"""Store revision 0004: runtime detections (data-formats §5, api.md "Runtime detections").

Migration up and down on a populated store; insert-or-ignore by id; every list filter; the
(ts desc, id asc) cursor; retention; the per-node and overview aggregates; and the timeline's
episode starts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.repo import DetectionFilter, Store

PROBE = "probe_cross_node_success"
START = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)


def at(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def det(
    n: int,
    minute: float = 0,
    *,
    entity: str = "worker-1",
    kind: str = "node",
    detector: str = "rules",
    risk: float = 0.8,
    features: tuple[str, ...] = (PROBE,),
) -> dict[str, Any]:
    return {
        "id": f"d_{n:016x}",
        "ts": at(minute),
        "detector": detector,
        "mode": "baseline",
        "entity_kind": kind,
        "entity": entity,
        "risk": risk,
        "contributing_signals": [
            {"feature": f, "entity": entity, "delta": -0.9, "weight": 0.5} for f in features
        ],
        "explanation": f"{entity} is unlike itself.",
        "rollout_id": None,
        "step_id": None,
    }


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=lambda: at(0))


# ---------------------------------------------------------------- migration


def test_v0004_upgrades_a_populated_v0003_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0003")
    assert "detections" not in inspect(engine).get_table_names()
    old = Store(engine, clock=lambda: at(0))
    old.add_audit(actor="token", action="assessment.create")

    upgrade(engine, "0004")
    assert current_revision(engine) == "0004"
    assert {i["name"] for i in inspect(engine).get_indexes("detections")} == {
        "ix_detections_ts",
        "ix_detections_entity",
        "ix_detections_detector",
    }
    store = Store(engine, clock=lambda: at(0))
    assert len(store.add_detections([det(1)])) == 1
    assert len(store.list_audit()) == 1  # data from earlier revisions survives

    downgrade(engine, "0003")
    assert current_revision(engine) == "0003"
    assert "detections" not in inspect(engine).get_table_names()
    assert len(store.list_audit()) == 1
    upgrade(engine)
    assert store.get_detection("d_0000000000000001") is None  # recreated empty
    upgrade(engine)  # idempotent


# ---------------------------------------------------------------- insert-or-ignore


def test_an_id_that_is_stored_is_skipped_and_only_new_documents_are_returned(store: Store) -> None:
    first = store.add_detections([det(1), det(2), det(1)])
    assert [d["id"] for d in first] == ["d_0000000000000001", "d_0000000000000002"]
    again = store.add_detections([det(2), det(3)])
    assert [d["id"] for d in again] == ["d_0000000000000003"]
    assert store.add_detections([]) == []
    page = store.list_detections(DetectionFilter(), limit=10)
    assert len(page.items) == 3


def test_a_detection_round_trips_in_the_data_formats_shape(store: Store) -> None:
    doc = det(1, features=(PROBE, "probe_dns_success"))
    store.add_detections([doc])
    assert store.get_detection(doc["id"]) == doc
    assert store.get_detection("d_ffffffffffffffff") is None


# ---------------------------------------------------------------- list filters and cursor


@pytest.fixture
def seeded(store: Store) -> Store:
    store.add_detections(
        [
            det(1, 0, entity="worker-1", risk=0.9, features=(PROBE, "probe_dns_success")),
            det(2, 1, entity="worker-2", risk=0.5, features=("cpu_saturation",), detector="holt-winters"),
            det(3, 2, entity="worker-1", risk=0.35, features=("probe_dns_success",)),
            det(4, 3, entity="cluster", kind="cluster", risk=0.7, features=("pending_pods",)),
            det(5, 3, entity="worker_1", risk=0.6, features=("cpu%saturation",)),
        ]
    )
    return store


def ids(store: Store, **kwargs: Any) -> list[int]:
    limit = kwargs.pop("limit", 50)
    page = store.list_detections(DetectionFilter(**kwargs), limit=limit)
    return [int(d["id"][2:], 16) for d in page.items]


def test_every_filter(seeded: Store) -> None:
    assert ids(seeded) == [4, 5, 3, 2, 1]  # newest first; equal ts by id ascending
    assert ids(seeded, entity_kind="cluster") == [4]
    assert ids(seeded, entity="worker-1") == [3, 1]
    assert ids(seeded, entity_kind="node", entity="worker-2") == [2]
    assert ids(seeded, detector="holt-winters") == [2]
    assert ids(seeded, min_risk=0.6) == [4, 5, 1]  # inclusive
    assert ids(seeded, feature="probe_dns_success") == [3, 1]  # any contributing signal
    assert ids(seeded, feature=PROBE) == [1]
    assert ids(seeded, feature="probe") == []  # a whole feature name, not a prefix
    assert ids(seeded, feature="cpu_saturation") == [2]
    assert ids(seeded, feature="cpu%saturation") == [5]  # LIKE wildcards are escaped
    assert ids(seeded, feature="cpu_saturatio_") == []
    assert ids(seeded, from_ts=at(1), to_ts=at(2)) == [3, 2]  # both bounds inclusive


def test_the_cursor_walks_every_row_once_across_equal_timestamps(seeded: Store) -> None:
    seen: list[int] = []
    cursor = None
    for _ in range(10):
        page = seeded.list_detections(DetectionFilter(), limit=2, cursor=cursor)
        seen.extend(int(d["id"][2:], 16) for d in page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [4, 5, 3, 2, 1]


# ---------------------------------------------------------------- retention and aggregates


def test_retention_deletes_only_old_rows(store: Store) -> None:
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
    old = det(1)
    old["ts"] = "2026-11-01T00:00:00Z"
    fresh = det(2)
    fresh["ts"] = "2026-12-15T00:00:00Z"
    store.add_detections([old, fresh])
    assert store.prune_detections(14, now=now) == 1
    assert [d["id"] for d in store.list_detections(DetectionFilter(), limit=10).items] == [fresh["id"]]
    assert store.prune_detections(14, now=now) == 0


def test_node_stats_counts_and_node_detections(seeded: Store) -> None:
    assert seeded.detection_stats_by_node(since_ts=at(0)) == {
        "worker-1": (2, 0.9),
        "worker-2": (1, 0.5),
        "worker_1": (1, 0.6),
    }
    assert seeded.detection_stats_by_node(since_ts=at(2)) == {"worker-1": (1, 0.35), "worker_1": (1, 0.6)}
    assert seeded.detection_counts(since_ts=at(0), investigate=0.6, pause=0.8) == {
        "last_24h": 5,
        "investigate": 3,
        "pause": 1,
    }
    assert seeded.detection_counts(since_ts=at(10), investigate=0.6, pause=0.8) == {
        "last_24h": 0,
        "investigate": 0,
        "pause": 0,
    }
    assert [d["id"][-1] for d in seeded.node_detections("worker-1", since_ts=at(0))] == ["3", "1"]
    assert len(seeded.node_detections("worker-1", since_ts=at(0), limit=1)) == 1
    assert seeded.node_detections("cluster", since_ts=at(0)) == []  # nodes only


# ---------------------------------------------------------------- timeline episodes


def starts(store: Store, **kwargs: Any) -> list[tuple[int, str]]:
    params: dict[str, Any] = {
        "from_ts": at(-60),
        "to_ts": at(600),
        "gap_seconds": 120.0,
        "after": None,
        "limit": 50,
    }
    params.update(kwargs)
    return [(int(d["id"][2:], 16), d["ts"]) for d in store.timeline_detections(**params)]


def test_a_sustained_fault_is_one_episode_and_a_fault_after_a_gap_is_another(store: Store) -> None:
    # Windows are one minute apart: ids 1..5 at minutes 0..4 are one episode; the next detection
    # comes 10 minutes later, past the 2-window gap, and starts a new one.
    store.add_detections([det(i + 1, i) for i in range(5)] + [det(10, 14), det(11, 15)])
    assert starts(store) == [(10, at(14)), (1, at(0))]


def test_a_gap_of_exactly_two_windows_continues_the_episode(store: Store) -> None:
    store.add_detections([det(1, 0), det(2, 2), det(3, 5)])  # 2 min apart (ok), then 3 min (new)
    assert starts(store) == [(3, at(5)), (1, at(0))]


def test_episodes_are_per_detector_entity_and_top_feature(store: Store) -> None:
    store.add_detections(
        [
            det(1, 0),
            det(2, 1, detector="holt-winters"),
            det(3, 1, entity="worker-2"),
            det(4, 1, features=("probe_dns_success",)),
            det(5, 2),
        ]
    )
    assert sorted(i for i, _ in starts(store)) == [1, 2, 3, 4]


def test_an_episode_that_began_before_the_window_does_not_restart_inside_it(store: Store) -> None:
    store.add_detections([det(i + 1, i) for i in range(10)])
    assert starts(store, from_ts=at(5)) == []  # all of it is one episode that started at minute 0
    assert starts(store, from_ts=at(0), to_ts=at(3)) == [(1, at(0))]
    # A detection long after the episode that falls in a later window starts a new one.
    store.add_detections([det(20, 30)])
    assert starts(store, from_ts=at(20)) == [(20, at(30))]


def test_episode_cursor_and_limit(store: Store) -> None:
    store.add_detections([det(1, 0), det(2, 10, entity="worker-2"), det(3, 20, entity="worker-3")])
    assert starts(store, limit=2) == [(3, at(20)), (2, at(10))]
    after = (at(10), "detection", "d_0000000000000002")
    assert starts(store, after=after) == [(1, at(0))]
    # A cursor of another type at the same timestamp: "change" sorts before "detection" in a tie,
    # so the detection at that timestamp is still to come; "finding" sorts after, so it is done.
    assert starts(store, after=(at(10), "change", "c_1")) == [(2, at(10)), (1, at(0))]
    assert starts(store, after=(at(10), "finding", "f_1")) == [(1, at(0))]


def test_episodes_are_keyed_by_the_top_feature_even_without_signals(store: Store) -> None:
    store.add_detections([det(1, 0, features=()), det(2, 1, features=()), det(3, 2, features=(PROBE, "x"))])
    found = store.timeline_detections(from_ts=at(-60), to_ts=at(60), gap_seconds=120.0, after=None, limit=10)
    assert [(d["id"][-1], d["feature"]) for d in found] == [("3", PROBE), ("1", "")]


@pytest.mark.slow  # about 20 s
def test_a_window_with_more_rows_than_the_old_read_cap_keeps_its_newest_episode(tmp_path: Path) -> None:
    # The old read was ascending and capped at 200,000 rows, so the newest episode was dropped.
    engine = sqlite_engine(tmp_path / "busy.db")
    upgrade(engine)
    store = Store(engine, clock=lambda: at(0))
    entities, minutes = 201, 1000  # 201,000 rows: one sustained episode per node from minute 0
    columns = (
        "id, ts, detector, mode, entity_kind, entity, risk, contributing_signals, features, "
        "explanation, rollout_id, step_id, created_at"
    )
    stamps = [at(m) for m in range(minutes)]
    with engine.begin() as connection:
        for e in range(entities):
            signals = f'[{{"feature": "{PROBE}", "entity": "w-{e}", "delta": -0.9, "weight": 1.0}}]'
            connection.exec_driver_sql(
                f"INSERT INTO detections ({columns}) VALUES (?, ?, 'rules', 'baseline', 'node', ?, 0.8, ?, "  # noqa: S608
                f"'|{PROBE}|', '', NULL, NULL, ?)",
                [(f"d_{e:06x}{m:010x}", stamps[m], f"w-{e}", signals, stamps[0]) for m in range(minutes)],
            )
    store.add_detections([det(10**9, 1500, entity="w-new")])
    found = store.timeline_detections(from_ts=at(0), to_ts=at(1600), gap_seconds=120.0, after=None, limit=3)
    assert [(d["entity"], d["ts"]) for d in found] == [("w-new", at(1500)), ("w-0", at(0)), ("w-1", at(0))]
    everything = store.timeline_detections(
        from_ts=at(0), to_ts=at(1600), gap_seconds=120.0, after=None, limit=1000
    )
    assert len(everything) == entities + 1  # one start per sustained episode, nothing else
    store.close()
    engine.dispose()


def test_the_episode_query_renders_for_postgres() -> None:
    from sqlalchemy.dialects import postgresql

    from kubepulse.store.repo import episode_starts

    statement = episode_starts(
        from_ts=at(0), to_ts=at(60), gap_seconds=120.0, after=(at(30), "detection", "d_1"), limit=5
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "lag(detections.ts) OVER (PARTITION BY" in sql
    assert "EXTRACT(EPOCH FROM CAST(episodes.ts AS TIMESTAMPTZ))" in sql
    assert "#>>" in sql  # the top feature: contributing_signals #>> '{0, feature}'
    assert "LIMIT" in sql


def test_flag_sources_are_recent_detections_at_or_above_the_threshold(store: Store) -> None:
    store.add_detections(
        [
            det(1, 0, risk=0.9),  # too old
            det(2, 10, risk=0.5),  # below the threshold
            det(3, 10, risk=0.6),
            det(4, 20, risk=0.95, entity="cluster", kind="cluster", features=(PROBE, "pending_pods")),
        ]
    )
    found = store.flag_sources(since_ts=at(5), min_risk=0.6)
    assert [(d["ts"], d["entity_kind"], d["risk"]) for d in found] == [
        (at(20), "cluster", 0.95),
        (at(10), "node", 0.6),
    ]
    assert [s["feature"] for s in found[0]["contributing_signals"]] == [PROBE, "pending_pods"]
