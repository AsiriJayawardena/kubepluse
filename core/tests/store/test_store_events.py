"""The Events store's rows (data-formats §10; `store/events.py` through the store backend).

Covered:
- one row per episode of (regarding, reason, reporting controller); deterministic ids;
- dedupe: the same Event version again adds nothing; a count increase adds only the increase;
  Event objects with different messages share the row and their counts add up;
- an older version never moves a row back; versions of one object in one batch count once;
- the 1-hour episode gap (exactly one hour joins, more starts a new row); an object already
  counted stays in its row; an occurrence within the gap of two rows joins the newer;
- a pod re-created under its name (another `regarding` uid) starts a new row, ids included; rows
  without a uid take the first one; the incident controller's rows carry `regarding_uid`;
- relist replays in any order and batching are idempotent; per-object counts are bounded;
- reads: the API list (filters, order, cursor), the incident controller's rows, an analysis pack's
  rows, timeline items (Warning only, keyset);
- retention in chunks;
- revision 0008 upgrades a populated 0007 store and downgrades cleanly.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect

from eventfixtures import backend
from incidentfixtures import at, image_change, ts
from kubepulse.incidents import event_from_object
from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.events import MAX_UIDS, EventFilter, EventObservation, event_id
from kubepulse.store.repo import ChangeFilter, CursorError, Store

POD = "/Pod/s14/web-1"
CRASH = "Back-off restarting failed container web in pod web-1_s14(uid-pod-web-1)"
PREVIOUS, REVISION = "0007", "0008"


def obs(
    uid: str = "u1",
    *,
    regarding: str = POD,
    reason: str = "BackOff",
    controller: str = "kubelet",
    note: str = CRASH,
    count: int = 1,
    first: float = 0,
    last: float | None = None,
    type_: str = "Warning",
    regarding_uid: str = "",
) -> EventObservation:
    return EventObservation(
        uid=uid,
        regarding=regarding,
        reason=reason,
        type=type_,
        reporting_controller=controller,
        note=note,
        count=count,
        first_seen=ts(first),
        last_seen=ts(first if last is None else last),
        regarding_uid=regarding_uid,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Store]:
    r = backend(tmp_path)
    yield r
    r.close()


def rows(repo: Store) -> list[dict[str, Any]]:
    return repo.list_events(EventFilter(), limit=500).items


# ---------------------------------------------------------------- merging


def test_a_new_event_object_inserts_one_row_with_its_count(repo: Store) -> None:
    stats = repo.merge_events([obs(count=3, first=0, last=40)])
    assert (stats.inserted, stats.updated, stats.unchanged, stats.occurrences) == (1, 0, 0, 3)
    (row,) = rows(repo)
    assert row == {
        "id": event_id(POD, "BackOff", "kubelet", ts(0)),
        "ts": ts(40),
        "first_seen": ts(0),
        "type": "Warning",
        "reason": "BackOff",
        "regarding": POD,
        "note": CRASH,
        "reporting_controller": "kubelet",
        "count": 3,
        "regarding_uid": None,  # for the incident controller; the API's KubeEvent drops it
    }
    assert re.fullmatch(r"e_[0-9a-f]{16}", row["id"])
    assert "uids" not in row  # per-object counts never leave the store


def test_the_same_version_again_adds_nothing(repo: Store) -> None:
    repo.merge_events([obs(count=3, last=40)])
    stats = repo.merge_events([obs(count=3, last=40)])
    assert (stats.inserted, stats.updated, stats.unchanged) == (0, 0, 1)
    assert rows(repo)[0]["count"] == 3


def test_a_count_increase_adds_only_the_increase_and_moves_ts(repo: Store) -> None:
    repo.merge_events([obs(count=3, last=40)])
    stats = repo.merge_events([obs(count=5, last=100, note="Back-off restarting failed container web (2)")])
    assert (stats.updated, stats.occurrences) == (1, 2)
    (row,) = rows(repo)
    assert (row["count"], row["ts"], row["first_seen"]) == (5, ts(100), ts(0))
    assert row["note"] == "Back-off restarting failed container web (2)"


def test_objects_with_different_messages_share_the_row_and_their_counts_add_up(repo: Store) -> None:
    repo.merge_events([obs("u1", note="Readiness probe failed: connection refused", count=4, last=60)])
    repo.merge_events([obs("u2", note="Readiness probe failed: timeout", count=2, first=70, last=90)])
    (row,) = rows(repo)
    assert row["count"] == 6
    assert row["note"] == "Readiness probe failed: timeout"  # the newest occurrence's message
    assert (row["first_seen"], row["ts"]) == (ts(0), ts(90))


def test_an_older_version_never_moves_the_row_back(repo: Store) -> None:
    repo.merge_events([obs(count=5, last=300, note="newest")])
    stats = repo.merge_events([obs(count=3, last=100, note="older")])
    assert stats.unchanged == 1
    (row,) = rows(repo)
    assert (row["count"], row["ts"], row["note"]) == (5, ts(300), "newest")


def test_versions_of_one_object_in_one_batch_count_once(repo: Store) -> None:
    stats = repo.merge_events(
        [obs(count=2, last=20), obs(count=4, last=50, note="later"), obs(count=3, last=30)]
    )
    assert stats.inserted == 1
    (row,) = rows(repo)
    assert (row["count"], row["ts"], row["note"]) == (4, ts(50), "later")


def test_the_reporting_controller_and_the_reason_are_part_of_the_key(repo: Store) -> None:
    repo.merge_events(
        [
            obs("u1"),
            obs("u2", controller="kube-scheduler"),
            obs(
                "u3", reason="Unhealthy", note="Liveness probe failed: HTTP probe failed with statuscode: 500"
            ),
        ]
    )
    assert len(rows(repo)) == 3


# ---------------------------------------------------------------- episodes


def test_more_than_an_hour_without_an_occurrence_starts_a_new_episode(repo: Store) -> None:
    repo.merge_events([obs("u1", count=2, first=0, last=60)])
    repo.merge_events([obs("u2", first=60 + 3600, last=60 + 3600)])  # exactly one hour later: joins
    repo.merge_events([obs("u3", count=7, first=60 + 7201, last=60 + 7300)])  # 3601 s after: new row
    newer, older = rows(repo)
    assert (older["count"], older["first_seen"], older["ts"]) == (3, ts(0), ts(3660))
    assert (newer["count"], newer["first_seen"], newer["ts"]) == (7, ts(7261), ts(7360))
    assert newer["id"] == event_id(POD, "BackOff", "kubelet", ts(7261)) != older["id"]


def test_an_occurrence_just_before_a_rows_start_joins_it(repo: Store) -> None:
    repo.merge_events([obs("u1", first=7200, last=7300)])
    repo.merge_events([obs("u2", first=3600, last=3600)])  # one hour before the start
    (row,) = rows(repo)
    assert (row["first_seen"], row["ts"], row["count"]) == (ts(3600), ts(7300), 2)
    assert row["id"] == event_id(POD, "BackOff", "kubelet", ts(7200))  # the id stays


def test_an_object_already_counted_stays_in_its_row_after_a_long_gap(repo: Store) -> None:
    repo.merge_events([obs("u1", count=1, first=0, last=0)])
    # A longer --event-ttl: the same object repeats two hours later.
    stats = repo.merge_events([obs("u1", count=2, first=0, last=7200)])
    assert stats.updated == 1
    (row,) = rows(repo)
    assert (row["count"], row["ts"]) == (2, ts(7200))


def test_an_occurrence_within_the_gap_of_two_rows_joins_the_newer(repo: Store) -> None:
    repo.merge_events([obs("u1", first=0, last=0)])
    repo.merge_events([obs("u2", first=5000, last=5000)])
    repo.merge_events([obs("u3", first=2500, last=2500)])
    newer, older = rows(repo)
    assert (newer["count"], newer["first_seen"]) == (2, ts(2500))
    assert older["count"] == 1


VM = "/Pod/kubepulse-system/kubepulse-vm-0"
REFUSED = "Readiness probe failed: dial tcp 10.244.2.9:8428: connect: connection refused"


def vm(uid: str, regarding_uid: str, **kw: Any) -> EventObservation:
    return obs(uid, regarding=VM, reason="Unhealthy", note=REFUSED, regarding_uid=regarding_uid, **kw)


def test_a_pod_recreated_under_its_name_starts_a_new_row(repo: Store) -> None:
    """S15 control: the drain re-creates the StatefulSet pod `kubepulse-vm-0` 21 s after its last
    readiness failure. Its own failures start a row of their own (another uid), not one more update
    of the old pod's row."""
    repo.merge_events([vm("ev-old", "uid-old", count=40, first=-2 * 86400, last=36)])
    stats = repo.merge_events([vm("ev-new", "uid-new", count=3, first=106, last=150)])
    assert stats.inserted == 1
    newer, older = rows(repo)
    assert (older["first_seen"], older["ts"], older["count"], older["regarding_uid"]) == (
        ts(-2 * 86400),
        ts(36),
        40,
        "uid-old",
    )
    assert (newer["first_seen"], newer["ts"], newer["count"], newer["regarding_uid"]) == (
        ts(106),
        ts(150),
        3,
        "uid-new",
    )
    assert newer["id"] == event_id(VM, "Unhealthy", "kubelet", ts(106), "uid-new")
    assert newer["id"] != event_id(VM, "Unhealthy", "kubelet", ts(106))
    # The old pod's Event object, seen again, stays in its row; another object about the new pod joins
    # the new pod's row; an occurrence of the old pod within the gap never joins the new pod's row.
    repo.merge_events([vm("ev-old", "uid-old", count=41, first=-2 * 86400, last=37)])
    repo.merge_events([vm("ev-new-2", "uid-new", count=2, first=160, last=170)])
    repo.merge_events([vm("ev-old-2", "uid-old", count=1, first=40, last=40)])
    newer, older = rows(repo)
    assert (older["count"], older["ts"], older["regarding_uid"]) == (42, ts(40), "uid-old")
    assert (newer["count"], newer["ts"], newer["regarding_uid"]) == (5, ts(170), "uid-new")
    # A relist of the same versions changes nothing.
    stats = repo.merge_events(
        [
            vm("ev-old", "uid-old", count=41, first=-2 * 86400, last=37),
            vm("ev-new", "uid-new", count=3, first=106, last=150),
            vm("ev-new-2", "uid-new", count=2, first=160, last=170),
            vm("ev-old-2", "uid-old", count=1, first=40, last=40),
        ]
    )
    assert (stats.inserted, stats.updated, stats.unchanged) == (0, 0, 4)


def test_a_row_without_a_regarding_uid_takes_the_first_one_then_splits(repo: Store) -> None:
    """Rows stored before the regarding uid was kept (and Events that name none) are joined by the
    gap alone; once a row knows a uid, another uid starts a new row."""
    repo.merge_events([vm("ev-1", "", count=5, first=0, last=50)])
    (row,) = rows(repo)
    assert row["regarding_uid"] is None
    repo.merge_events([vm("ev-2", "uid-a", count=2, first=60, last=70)])
    (row,) = rows(repo)
    assert (row["count"], row["regarding_uid"]) == (7, "uid-a")
    repo.merge_events([vm("ev-3", "uid-b", first=80, last=80)])
    newer, older = rows(repo)
    assert (older["count"], older["regarding_uid"]) == (7, "uid-a")
    assert (newer["count"], newer["regarding_uid"]) == (1, "uid-b")
    # An Event that names no object uid joins the newest row within the gap, as before.
    repo.merge_events([vm("ev-4", "", first=90, last=90)])
    assert [r["count"] for r in rows(repo)] == [2, 7]


def test_the_incident_controllers_rows_carry_the_regarding_uid(repo: Store) -> None:
    repo.merge_events([vm("ev-new", "uid-new", count=3, first=106, last=150)])
    (found,) = repo.event_rows_since(ts(100), reasons=("Unhealthy",), kinds=(("", "Pod"),), limit=10)
    record = event_from_object(found)
    assert record is not None
    assert (record.regarding_uid, record.ref) == ("uid-new", found["id"])


def episodes(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Rows without their ids: an id names the first object a row was created from, so it depends
    on arrival order, while episodes, counts and messages do not."""
    return sorted(
        (r["regarding"], r["reason"], r["first_seen"], r["ts"], r["count"], r["note"]) for r in items
    )


@pytest.mark.parametrize("seed_value", [1, 7, 23])
def test_relist_replays_in_any_order_or_batching_are_idempotent(tmp_path: Path, seed_value: int) -> None:
    versions = [
        obs(f"u{i}", reason=reason, count=c, first=f, last=f + 30 * c, note=f"{reason} {i}")
        for i, (reason, c, f) in enumerate(
            [
                ("BackOff", 3, 0),
                ("BackOff", 2, 100),
                ("Unhealthy", 9, 50),
                ("BackOff", 1, 9000),
                ("Failed", 4, 10),
            ]
        )
    ]
    reference = backend(tmp_path / "ref")
    replayed = backend(tmp_path / "replay")
    try:
        reference.merge_events(versions)
        rng = random.Random(seed_value)
        first_pass: list[dict[str, Any]] = []
        for attempt in range(3):  # three lists of the same objects, shuffled and split differently
            shuffled = rng.sample(versions, len(versions))
            cut = rng.randrange(1, len(shuffled))
            replayed.merge_events(shuffled[:cut])
            stats = replayed.merge_events(shuffled[cut:])
            if attempt == 0:
                first_pass = rows(replayed)
            else:
                assert (stats.inserted, stats.updated) == (0, 0)
                assert rows(replayed) == first_pass  # ids included: a relist changes nothing
        assert episodes(rows(replayed)) == episodes(rows(reference))
        assert sum(r["count"] for r in rows(reference)) == 19
    finally:
        reference.close()
        replayed.close()


def test_per_object_counts_are_bounded_per_row(repo: Store) -> None:
    repo.merge_events([obs(f"u{i:03d}", first=i, last=i) for i in range(MAX_UIDS + 2)])
    (row,) = rows(repo)
    assert row["count"] == MAX_UIDS + 2
    # The two oldest objects were forgotten: seen again, they count again (documented, data-formats §10).
    stats = repo.merge_events([obs("u000", first=0, last=0)])
    assert stats.updated == 1
    stats = repo.merge_events([obs(f"u{MAX_UIDS + 1:03d}", first=MAX_UIDS + 1, last=MAX_UIDS + 1)])
    assert stats.unchanged == 1  # a recent object is still remembered


# ---------------------------------------------------------------- reads


def seed(repo: Store) -> None:
    repo.merge_events(
        [
            obs("a", regarding="/Pod/s14/web-1", reason="BackOff", count=4, first=0, last=200),
            obs("b", regarding="/Pod/s14/web-2", reason="Unhealthy", first=50, last=150, note="probe"),
            obs("c", regarding="/Pod/shop/api-1", reason="Pulled", type_="Normal", first=60, last=60),
            obs("d", regarding="/Node//worker-1", reason="NodeNotReady", type_="Normal", first=90, last=90),
            obs(
                "e",
                regarding="apps/Deployment/s14/web",
                reason="ScalingReplicaSet",
                controller="deployment-controller",
                type_="Normal",
                first=10,
                last=10,
            ),
            obs(
                "f",
                regarding="/Pod/s14/web-1",
                reason="Failed",
                first=300,
                last=300,
                note="Error: ErrImagePull",
            ),
        ]
    )


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [f"{i['regarding']}#{i['reason']}" for i in items]


def test_the_list_is_latest_occurrence_first_and_filters(repo: Store) -> None:
    seed(repo)
    assert ids(rows(repo)) == [
        "/Pod/s14/web-1#Failed",
        "/Pod/s14/web-1#BackOff",
        "/Pod/s14/web-2#Unhealthy",
        "/Node//worker-1#NodeNotReady",
        "/Pod/shop/api-1#Pulled",
        "apps/Deployment/s14/web#ScalingReplicaSet",
    ]

    def page(**kw: Any) -> list[str]:
        return ids(repo.list_events(EventFilter(**kw), limit=50).items)

    assert page(object_key="/Pod/s14/web-1") == ["/Pod/s14/web-1#Failed", "/Pod/s14/web-1#BackOff"]
    assert page(namespace="") == ["/Node//worker-1#NodeNotReady"]
    assert page(namespace="s14", kind="Deployment") == ["apps/Deployment/s14/web#ScalingReplicaSet"]
    assert page(reasons=("Unhealthy", "Pulled")) == ["/Pod/s14/web-2#Unhealthy", "/Pod/shop/api-1#Pulled"]
    assert page(types=("Warning",)) == [
        "/Pod/s14/web-1#Failed",
        "/Pod/s14/web-1#BackOff",
        "/Pod/s14/web-2#Unhealthy",
    ]
    # The window selects episodes that overlap it: BackOff ran from 0 to 200.
    assert page(from_ts=ts(160), to_ts=ts(250)) == ["/Pod/s14/web-1#BackOff"]
    assert page(from_ts=ts(100), to_ts=ts(100)) == ["/Pod/s14/web-1#BackOff", "/Pod/s14/web-2#Unhealthy"]


def test_the_list_pages_with_an_opaque_cursor(repo: Store) -> None:
    seed(repo)
    seen: list[str] = []
    cursor = None
    while True:
        result = repo.list_events(EventFilter(), limit=4, cursor=cursor)
        seen.extend(ids(result.items))
        if result.next_cursor is None:
            break
        cursor = result.next_cursor
    assert seen == ids(rows(repo))
    with pytest.raises(CursorError):
        repo.list_events(EventFilter(), limit=4, cursor="not-a-cursor")


def test_get_event_by_id(repo: Store) -> None:
    seed(repo)
    first = rows(repo)[0]
    assert repo.get_event(first["id"]) == first
    assert repo.get_event("e_0000000000000000") is None


def test_the_incident_controller_reads_recent_rows_of_its_reasons_about_pods_and_nodes(
    repo: Store,
) -> None:
    seed(repo)
    reasons = ("BackOff", "Failed", "FailedScheduling", "InspectFailed", "Unhealthy", "NodeNotReady")
    found = repo.event_rows_since(ts(100), reasons=reasons, kinds=(("", "Pod"), ("", "Node")), limit=100)
    assert ids(found) == ["/Pod/s14/web-1#Failed", "/Pod/s14/web-1#BackOff", "/Pod/s14/web-2#Unhealthy"]
    # The row shape is what `incidents.event_from_object` reads as an Events-store row.
    record = event_from_object(found[1])
    assert record is not None
    assert (record.reason, record.regarding, record.count, record.first_seen, record.last_seen) == (
        "BackOff",
        POD,
        4,
        ts(0),
        ts(200),
    )
    assert record.ref == found[1]["id"]
    assert len(repo.event_rows_since(ts(0), reasons=(), kinds=(), limit=2)) == 2


def test_an_analysis_pack_reads_rows_about_its_objects(repo: Store) -> None:
    seed(repo)
    found = repo.event_rows_about(["/Pod/s14/web-1", "/Node//worker-1"], since=ts(100), limit=10)
    assert ids(found) == ["/Pod/s14/web-1#Failed", "/Pod/s14/web-1#BackOff"]
    assert repo.event_rows_about([], since=ts(0), limit=10) == []


def test_timeline_items_are_warning_rows_by_first_seen_with_a_keyset(repo: Store) -> None:
    seed(repo)
    items = repo.timeline_events(from_ts=ts(0), to_ts=ts(1000), after=None, limit=10)
    assert ids(items) == ["/Pod/s14/web-1#Failed", "/Pod/s14/web-2#Unhealthy", "/Pod/s14/web-1#BackOff"]
    first = items[0]
    after = repo.timeline_events(
        from_ts=ts(0), to_ts=ts(1000), after=(first["first_seen"], "event", first["id"]), limit=10
    )
    assert ids(after) == ids(items[1:])
    assert repo.timeline_events(from_ts=ts(20), to_ts=ts(100), after=None, limit=10) == [items[1]]


# ---------------------------------------------------------------- retention


def test_retention_deletes_rows_whose_latest_occurrence_is_older_in_chunks(repo: Store) -> None:
    now = at(0) + timedelta(days=30)
    repo.merge_events(
        [obs(f"old{i}", regarding=f"/Pod/s14/old-{i}", first=-100 - i, last=-10) for i in range(5)]
    )
    # Still occurring inside the window: kept even though it started long ago.
    repo.merge_events([obs("long", regarding="/Pod/s14/long", first=-100, last=10)])
    assert repo.count_events() == 6
    assert repo.prune_events(30, now=now, chunk=2) == 5
    assert ids(rows(repo)) == ["/Pod/s14/long#BackOff"]
    assert repo.prune_events(30, now=now, chunk=2) == 0
    assert repo.count_events() == 1


# ---------------------------------------------------------------- migration


def test_the_events_revision_upgrades_a_populated_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, PREVIOUS)
    assert "events" not in inspect(engine).get_table_names()
    change, _ = image_change("v2", at_s=0)
    Store(engine, clock=lambda: ts(0)).add_changes([change.document()])  # written by revision 0007 code

    upgrade(engine, REVISION)
    assert current_revision(engine) == REVISION
    assert {i["name"] for i in inspect(engine).get_indexes("events")} == {
        "ix_events_ts",
        "ix_events_first_seen",
        "ix_events_object",
        "ix_events_reason",
    }
    store = Store(engine, clock=lambda: ts(0))
    assert [c["id"] for c in store.list_changes(ChangeFilter(), limit=10).items] == [change.id]  # kept
    store.merge_events([obs(count=3, last=40)])
    assert store.count_events() == 1

    downgrade(engine, PREVIOUS)
    assert current_revision(engine) == PREVIOUS
    assert "events" not in inspect(engine).get_table_names()
    assert [c["id"] for c in Store(engine).list_changes(ChangeFilter(), limit=10).items] == [change.id]
    upgrade(engine, REVISION)
    assert Store(engine).count_events() == 0  # recreated empty
    upgrade(engine)  # idempotent at head
    engine.dispose()
