"""Store revision 0005: rollouts, their steps and recommendations (api.md "Rollouts").

Migration up and down on a populated store; upsert of a rollout with its steps and one
recommendation per window; two rollouts under one monitor name; listing with phases and the cursor;
step order; history; counts; retention; the timeline's step items (a shared step under the rollout
that started first); and the detection filters by rollout, step and mode.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, text

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.repo import DetectionFilter, Store

START = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
NEW_TABLES = {"rollouts", "rollout_steps", "recommendations"}


def at(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def rollout(rid: str, minute: float = 0, **values: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": rid,
        "cr_name": f"m-{rid}",
        "cr_uid": f"uid-{rid}",
        "origin": "auto",
        "phase": "Watching",
        "reason": None,
        "kind": "kubeadm",
        "from_version": "1.23",
        "to_version": "1.24",
        "started_at": at(minute),
        "ended_at": None,
        "cohorts": {"upgraded": ["cp-1"], "pending": ["w1", "w2"]},
        "current_step": None,
        "action": None,
        "risk": None,
        "recommendation": None,
        "hysteresis": None,
        "status": {"phase": "Watching"},
    }
    doc.update(values)
    return doc


def step(sid: str, kind: str, node: str, start: float, end: float | None = None) -> dict[str, Any]:
    return {
        "id": sid,
        "kind": kind,
        "node": node,
        "ts_start": at(start),
        "ts_end": at(end) if end is not None else None,
    }


def rec(rid: str, minute: float, action: str = "continue", risk: float = 0.0) -> dict[str, Any]:
    return {
        "rollout_id": rid,
        "ts": at(minute),
        "action": action,
        "risk": risk,
        "reasons": ["d_0000000000000001"] if action != "continue" else [],
        "hysteresis": {"state": action, "since": at(0)},
    }


def detection(n: int, minute: float, **values: Any) -> dict[str, Any]:
    doc = {
        "id": f"d_{n:016x}",
        "ts": at(minute),
        "detector": "rules",
        "mode": "baseline",
        "entity_kind": "node",
        "entity": "w1",
        "risk": 0.8,
        "contributing_signals": [{"feature": "node_ready", "entity": "w1", "delta": -1.0, "weight": 1.0}],
        "explanation": "w1 is not Ready.",
        "rollout_id": None,
        "step_id": None,
    }
    doc.update(values)
    return doc


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=lambda: at(0))


# ---------------------------------------------------------------- migration


def test_v0005_upgrades_a_populated_v0004_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0004")
    assert not NEW_TABLES & set(inspect(engine).get_table_names())
    old = Store(engine, clock=lambda: at(0))
    with engine.begin() as connection:  # a detection written by revision 0004 code
        connection.execute(
            text(
                "INSERT INTO detections (id, ts, detector, mode, entity_kind, entity, risk, "
                "contributing_signals, features, explanation, created_at) VALUES "
                "('d_0000000000000001', :ts, 'rules', 'baseline', 'node', 'w1', 0.8, '[]', '', 'x', :ts)"
            ),
            {"ts": at(0)},
        )
    old.add_audit(actor="token", action="assessment.create")

    upgrade(engine, "0005")
    assert current_revision(engine) == "0005"
    assert set(inspect(engine).get_table_names()) >= NEW_TABLES
    assert {i["name"] for i in inspect(engine).get_indexes("rollouts")} == {
        "ix_rollouts_started",
        "ix_rollouts_phase",
        "ix_rollouts_cr",
    }
    assert {i["name"] for i in inspect(engine).get_indexes("rollout_steps")} == {
        "ix_rollout_steps_rollout",
        "ix_rollout_steps_start",
    }
    assert {i["name"] for i in inspect(engine).get_indexes("recommendations")} == {
        "ux_recommendations_window"
    }
    assert "ix_detections_rollout" in {i["name"] for i in inspect(engine).get_indexes("detections")}
    upgrade(engine)  # today's models write the columns later revisions add (0009: settled_at)
    store = Store(engine, clock=lambda: at(0))
    store.save_rollout(
        rollout("r_000000000001"), [step("s_1", "node_cordon", "w1", 1)], rec("r_000000000001", 1)
    )
    assert store.get_detection("d_0000000000000001") is not None  # data from earlier revisions survives
    assert len(store.list_audit()) == 1

    downgrade(engine, "0004")
    assert current_revision(engine) == "0004"
    assert not NEW_TABLES & set(inspect(engine).get_table_names())
    assert "ix_detections_rollout" not in {i["name"] for i in inspect(engine).get_indexes("detections")}
    with engine.connect() as connection:  # read as revision 0004 code would (no 0013 columns yet)
        assert connection.execute(text("SELECT id FROM detections")).scalars().all() == ["d_0000000000000001"]
    upgrade(engine)
    assert store.get_rollout_row("r_000000000001") is None  # recreated empty
    upgrade(engine)  # idempotent


def test_v0009_adds_settled_at_to_a_populated_v0008_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    """Review M2: `settled_at` marks an aborted rollout whose nodes all reached its target."""
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0008")
    columns = "id, cr_name, cr_uid, origin, phase, reason, kind, from_version, to_version, started_at"
    with engine.begin() as conn:  # a row written by revision 0008 code (no settled_at column yet)
        conn.exec_driver_sql(
            f"INSERT INTO rollouts ({columns}, cohorts, created_at, updated_at) VALUES "  # noqa: S608
            "('r_000000000009', 'mine', 'uid-1', 'user', 'Aborted', 'MonitorDeleted', 'manual', "
            f"'1.23', '1.24', '{at(0)}', '{{}}', '{at(0)}', '{at(0)}')"
        )
    assert "settled_at" not in {c["name"] for c in inspect(engine).get_columns("rollouts")}

    upgrade(engine, "0009")
    assert current_revision(engine) == "0009"
    store = Store(engine, clock=lambda: at(5))
    row = store.get_rollout_row("r_000000000009")
    assert row is not None
    assert (row["phase"], row["reason"], row["settled_at"]) == ("Aborted", "MonitorDeleted", None)
    store.update_rollout("r_000000000009", settled_at=at(90))
    assert store.rollout_rows()[0]["settled_at"] == at(90)
    store.save_rollout(rollout("r_000000000010", 100))  # a save without the column leaves it null
    assert store.get_rollout_row("r_000000000010")["settled_at"] is None  # type: ignore[index]

    downgrade(engine, "0008")
    assert current_revision(engine) == "0008"
    assert "settled_at" not in {c["name"] for c in inspect(engine).get_columns("rollouts")}
    with engine.connect() as conn:
        ids = [r[0] for r in conn.exec_driver_sql("SELECT id FROM rollouts ORDER BY id")]
    assert ids == ["r_000000000009", "r_000000000010"]  # rows survive the downgrade
    upgrade(engine)
    assert Store(engine).get_rollout_row("r_000000000009")["settled_at"] is None  # type: ignore[index]
    engine.dispose()


def test_settled_at_is_never_served(store: Store) -> None:
    store.save_rollout(rollout("r_000000000011", phase="Aborted", reason="MonitorDeleted"))
    store.update_rollout("r_000000000011", settled_at=at(30))
    (item,) = store.list_rollouts(limit=10).items
    assert "settled_at" not in item


# ---------------------------------------------------------------- upsert


def test_a_rollout_is_upserted_with_its_steps_and_one_recommendation_per_window(store: Store) -> None:
    rid = "r_000000000001"
    store.save_rollout(
        rollout(rid),
        [step("s_a", "node_cordon", "w1", 1), step("s_b", "node_drain", "w1", 1)],
        rec(rid, 1),
    )
    store.save_rollout(
        rollout(rid, action="pause", risk=0.9, phase="Watching"),
        [step("s_a", "node_cordon", "w1", 1, 4), step("s_c", "node_upgrade", "w1", 2)],
        rec(rid, 2, "pause", 0.9),
    )
    store.save_rollout(rollout(rid), [], rec(rid, 2, "continue", 0.1))  # the same window again
    store.save_rollout(rollout(rid), [], None)
    row = store.get_rollout_row(rid)
    assert row is not None
    assert row["action"] is None  # the last save set it again
    assert row["created_at"] == at(0)
    steps = store.rollout_steps(rid)
    assert [(s["id"], s["ts_end"]) for s in steps] == [("s_a", at(4)), ("s_b", None), ("s_c", None)]
    history = store.rollout_history(rid)
    assert [(h["ts"], h["action"]) for h in history] == [(at(1), "continue"), (at(2), "pause")]
    assert history[1] == {
        "rollout_id": rid,
        "ts": at(2),
        "action": "pause",
        "risk": 0.9,
        "reasons": ["d_0000000000000001"],
        "hysteresis": {"state": "pause", "since": at(0)},
    }


def test_update(store: Store) -> None:
    rid = "r_000000000002"
    store.save_rollout(rollout(rid), [step("s_a", "node_cordon", "w1", 1)], rec(rid, 1))
    updated = store.update_rollout(rid, phase="Aborted", reason="Superseded", ended_at=at(5), id="r_x")
    assert updated is not None
    assert (updated["id"], updated["phase"], updated["reason"]) == (rid, "Aborted", "Superseded")
    assert store.update_rollout("r_ffffffffffff", phase="Aborted") is None


def test_two_rollouts_under_one_monitor_name_keep_their_own_rows(store: Store) -> None:
    """Review M2: a new monitor under an old name has its own id, and saving it deletes nothing."""
    first, second = "r_000000000002", "r_000000000003"
    store.save_rollout(
        rollout(first, cr_name="upgrade", cr_uid="uid-1", phase="Aborted", reason="MonitorDeleted"),
        [step("s_a", "node_cordon", "w1", 1)],
        rec(first, 1),
    )
    store.save_rollout(
        rollout(second, 10, cr_name="upgrade", cr_uid="uid-2"),
        [step("s_z", "node_cordon", "w2", 11)],
        rec(second, 11),
    )
    one, two = store.get_rollout_row(first), store.get_rollout_row(second)
    assert one is not None
    assert two is not None
    assert (one["phase"], one["cr_uid"], one["started_at"]) == ("Aborted", "uid-1", at(0))
    assert (two["phase"], two["cr_uid"], two["started_at"]) == ("Watching", "uid-2", at(10))
    assert [s["id"] for s in store.rollout_steps(first)] == ["s_a"]
    assert [s["id"] for s in store.rollout_steps(second)] == ["s_z"]
    assert [h["ts"] for h in store.rollout_history(first)] == [at(1)]
    assert [h["ts"] for h in store.rollout_history(second)] == [at(11)]


# ---------------------------------------------------------------- reads


def test_list_phases_cursor_and_counts(store: Store) -> None:
    store.save_rollout(rollout("r_000000000001", 0, phase="Completed", ended_at=at(30)))
    store.save_rollout(rollout("r_000000000002", 60, phase="Aborted", reason="Superseded"))
    store.save_rollout(rollout("r_000000000003", 60))
    store.save_rollout(rollout("r_000000000004", 90, origin="user"))
    page = store.list_rollouts(limit=10)
    assert [i["id"] for i in page.items] == [
        "r_000000000004",
        "r_000000000002",
        "r_000000000003",
        "r_000000000001",
    ]
    assert page.next_cursor is None
    watching = store.list_rollouts(phases=("Watching",), limit=10)
    assert [i["id"] for i in watching.items] == ["r_000000000004", "r_000000000003"]
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        part = store.list_rollouts(limit=1, cursor=cursor)
        seen.extend(i["id"] for i in part.items)
        cursor = part.next_cursor
        if cursor is None:
            break
    assert seen == [i["id"] for i in page.items]
    assert store.count_rollouts("Watching") == 2
    assert store.count_rollouts("Completed") == 1
    summary = page.items[-1]
    assert summary == {
        "id": "r_000000000001",
        "name": "m-r_000000000001",
        "origin": "auto",
        "phase": "Completed",
        "reason": None,
        "kind": "kubeadm",
        "from_version": "1.23",
        "to_version": "1.24",
        "started_at": at(0),
        "ended_at": at(30),
        "cohorts": {"upgraded": 1, "pending": 2},
        "current_step": None,
        "recommendation": None,
        "updated_at": at(0),
    }


def test_steps_are_ordered_like_the_context_and_history_keeps_the_latest(store: Store) -> None:
    rid = "r_000000000001"
    store.save_rollout(
        rollout(rid),
        [
            step("s_9", "node_uncordon", "w1", 5, 5),
            step("s_1", "node_drain", "w1", 1, 2),
            step("s_2", "node_cordon", "w1", 1, 5),
            step("s_3", "cp_upgrade", "cp-1", 0, 0),
            step("s_4", "node_cordon", "a-node", 1),
        ],
    )
    assert [s["id"] for s in store.rollout_steps(rid)] == ["s_3", "s_4", "s_2", "s_1", "s_9"]
    for minute in range(10):
        store.save_rollout(rollout(rid), [], rec(rid, minute))
    latest = store.rollout_history(rid, limit=3)
    assert [h["ts"] for h in latest] == [at(7), at(8), at(9)]  # the latest, oldest first


def test_the_open_steps_are_those_of_this_rollout_that_have_not_ended(store: Store) -> None:
    store.save_rollout(
        rollout("r_000000000001"),
        [step("s_1", "node_drain", "w1", 1, 2), step("s_2", "node_upgrade", "w1", 2)],
    )
    store.save_rollout(rollout("r_000000000002"), [step("s_3", "node_upgrade", "w2", 2)])
    assert store.open_rollout_steps("r_000000000001") == [{"kind": "node_upgrade", "node": "w1"}]
    assert store.open_rollout_steps("r_000000000003") == []


def test_retention_deletes_finished_rollouts_and_old_history(store: Store) -> None:
    now = datetime(2026, 12, 30, 0, 0, 0, tzinfo=UTC)
    old, recent, live = "r_000000000001", "r_000000000002", "r_000000000003"
    store.save_rollout(
        rollout(old, phase="Completed", ended_at=at(10)), [step("s_1", "node_cordon", "w1", 1)], rec(old, 1)
    )
    store.save_rollout(
        rollout(recent, phase="Completed", ended_at="2026-12-29T00:00:00Z"),
        [step("s_2", "node_cordon", "w1", 1)],
        rec(recent, 1),
    )
    store.save_rollout(rollout(live), [step("s_3", "node_cordon", "w1", 1)], rec(live, 1))
    store.save_rollout(rollout(live), [], {**rec(live, 1), "ts": "2026-12-29T12:00:00Z"})
    assert store.prune_rollouts(7, now=now) == 1
    assert store.get_rollout_row(old) is None
    assert store.rollout_steps(old) == []
    assert store.rollout_history(old) == []
    assert store.get_rollout_row(recent) is not None
    assert [s["id"] for s in store.rollout_steps(live)] == ["s_3"]  # a watched rollout keeps its steps
    assert [h["ts"] for h in store.rollout_history(live)] == ["2026-12-29T12:00:00Z"]  # old rows pruned
    assert store.prune_rollouts(7, now=now) == 0


def test_timeline_steps_one_item_per_step_start_with_the_older_rollout(store: Store) -> None:
    a, b = "r_00000000000a", "r_00000000000b"
    store.save_rollout(rollout(a), [step("s_1", "node_cordon", "w1", 1), step("s_2", "node_drain", "w1", 1)])
    store.save_rollout(
        rollout(b, from_version="1.24", to_version="1.25"),
        [step("s_1", "node_cordon", "w1", 1), step("s_3", "node_upgrade", "w1", 3)],
    )
    items = store.timeline_steps(from_ts=at(0), to_ts=at(10), after=None, limit=10)
    assert [(i["id"], i["rollout_id"]) for i in items] == [("s_3", b), ("s_1", a), ("s_2", a)]
    assert items[0] == {
        "id": "s_3",
        "kind": "node_upgrade",
        "node": "w1",
        "ts_start": at(3),
        "rollout_id": b,
        "from_version": "1.24",
        "to_version": "1.25",
    }
    after = store.timeline_steps(from_ts=at(0), to_ts=at(10), after=(at(1), "step", "s_1"), limit=10)
    assert [i["id"] for i in after] == ["s_2"]
    assert store.timeline_steps(from_ts=at(2), to_ts=at(10), after=None, limit=10)[0]["id"] == "s_3"
    assert len(store.timeline_steps(from_ts=at(0), to_ts=at(10), after=None, limit=1)) == 1
    # "step" sorts after every other type, so a cursor of another type at the same timestamp still
    # has the step item to come; a step cursor resumes after its own id.
    window = {"from_ts": at(0), "to_ts": at(10), "limit": 10}
    assert [i["id"] for i in store.timeline_steps(after=(at(3), "remediation", "x"), **window)] == [
        "s_3",
        "s_1",
        "s_2",
    ]
    assert [i["id"] for i in store.timeline_steps(after=(at(3), "step", "s_3"), **window)] == ["s_1", "s_2"]


def test_a_shared_step_goes_to_the_rollout_that_started_first_not_the_smaller_id(store: Store) -> None:
    """Review m3: the older rollout is the earliest `started_at`; the id only breaks a tie."""
    older, newer = "r_ffffffffff01", "r_000000000001"  # the older one has the larger id
    store.save_rollout(rollout(older, 0), [step("s_1", "node_cordon", "w1", 5)])
    store.save_rollout(
        rollout(newer, 4, from_version="1.24", to_version="1.25"),
        [step("s_1", "node_cordon", "w1", 5), step("s_2", "node_drain", "w1", 6)],
    )
    items = store.timeline_steps(from_ts=at(0), to_ts=at(10), after=None, limit=10)
    assert [(i["id"], i["rollout_id"]) for i in items] == [("s_2", newer), ("s_1", older)]
    assert (items[1]["from_version"], items[1]["to_version"]) == ("1.23", "1.24")
    # The cursor still pages through one item per step.
    page = store.timeline_steps(from_ts=at(0), to_ts=at(10), after=None, limit=1)
    assert [i["id"] for i in page] == ["s_2"]
    rest = store.timeline_steps(from_ts=at(0), to_ts=at(10), after=(at(6), "step", "s_2"), limit=10)
    assert [(i["id"], i["rollout_id"]) for i in rest] == [("s_1", older)]
    # A tie on the start: the smaller id.
    store.save_rollout(rollout("r_00000000000a", 0), [step("s_9", "node_uncordon", "w2", 7)])
    store.save_rollout(rollout("r_00000000000b", 0), [step("s_9", "node_uncordon", "w2", 7)])
    (tied,) = store.timeline_steps(from_ts=at(7), to_ts=at(7), after=None, limit=10)
    assert tied["rollout_id"] == "r_00000000000a"


def test_detections_filter_by_rollout_step_and_mode(store: Store) -> None:
    store.add_detections(
        [
            detection(
                1, 1, rollout_id="r_1", step_id="s_1", mode="step", entity_kind="cluster", entity="cluster"
            ),
            detection(2, 2, rollout_id="r_1", step_id="s_2", mode="cohort"),
            detection(3, 3, rollout_id="r_2", step_id="s_9"),
            detection(4, 4),
        ]
    )

    def ids(**kwargs: Any) -> list[int]:
        return [
            int(d["id"][2:], 16) for d in store.list_detections(DetectionFilter(**kwargs), limit=10).items
        ]

    assert ids(rollout_id="r_1") == [2, 1]
    assert ids(rollout_id="r_1", step_id="s_1") == [1]
    assert ids(rollout_id="r_1", mode="cohort") == [2]
    assert ids(rollout_id="r_3") == []
    assert ids() == [4, 3, 2, 1]
