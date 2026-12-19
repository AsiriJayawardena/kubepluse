"""Change records for linking (`service/linkchanges.py`; data-formats §9, "Change records for
linking"; review 2026-12-18, M1).

The incident loop used to read every change since the oldest open incident's open time minus the
lookback (up to 10,000 rows, the newest) every 15 s. Now a term keeps only the windows linking reads
and reads what was inserted since its last read, by insert order. Covered:

- a long-open incident under heavy change traffic: each round reads only the rows inserted since
  the previous one (a full read of the windows every 5 minutes stays far below the old 10,000),
  the cache holds the windows only, a record inserted late with an old `ts` is still linked, and a
  new term's restore keeps the likely cause without an update;
- the windows: one per open time plus the recent one, merged, never older than 24 hours;
- the cache: a record committed out of insert order is found by the periodic full read, a store
  whose highest `seq` went back is read in full again, and the cap keeps the newest records.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from incidentcore import Replica
from incidentfixtures import BACKOFF_PULL, NOT_FOUND, REGISTRY, image_change, node, pod, ts
from kubepulse.service.linkchanges import MAX_AGE, LinkChanges, windows
from kubepulse.store.repo import ChangeFilter, ChangeHeads, IncidentFilter

DEPLOY = "apps/Deployment/s14/s14-web"
NEW_HASH = "7f4b8c9d6"
STEP = 15
TRAFFIC = 40  # unrelated change records per 15 s round: 160 a minute, 9,600 an hour
LOOKBACK = 30 * 60


class Counting:
    """The real store, counting the change rows the controller reads."""

    def __init__(self, store: Any) -> None:
        self._store = store
        self.since = 0
        self.between = 0
        self.listed: list[ChangeFilter] = []

    def reset(self) -> None:
        self.since = self.between = 0
        self.listed = []

    def change_heads_since(self, seq: int, *, limit: int) -> ChangeHeads:
        heads: ChangeHeads = self._store.change_heads_since(seq, limit=limit)
        self.since += len(heads.items)
        return heads

    def change_heads_between(self, *args: Any, **kwargs: Any) -> Any:
        items, after = self._store.change_heads_between(*args, **kwargs)
        self.between += len(items)
        return items, after

    def list_changes(self, flt: ChangeFilter, **kwargs: Any) -> Any:
        self.listed.append(flt)
        return self._store.list_changes(flt, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


def traffic(n: int, at_s: float) -> dict[str, Any]:
    """An unrelated change record (another namespace's Deployment), stamped `at_s`."""
    return {
        "id": f"c_{n:030x}",
        "ts": ts(at_s),
        "object": f"apps/Deployment/other/app-{n % 50}",
        "op": "update",
        "actor": "controller",
        "manager": "hpa",
        "category": "workload",
        "summary": ["replicas 2 -> 3"],
        "fields": ["spec.replicas"],
        "diff": {"ops": [{"op": "replace", "path": "/spec/replicas", "value": 3, "before": 2}]},
    }


def late_env_change(at_s: float) -> dict[str, Any]:
    """A change to the incident's own Deployment, inserted long after its `ts` (managedFields time)."""
    return {
        "id": "c_" + "e" * 30,
        "ts": ts(at_s),
        "object": DEPLOY,
        "op": "update",
        "actor": "user",
        "manager": "kubectl-edit",
        "category": "workload",
        "summary": ["env LOG_LEVEL changed"],
        "fields": ["spec.template.spec.containers[web].env"],
        "diff": {"ops": [{"op": "replace", "path": "/x", "key": "LOG_LEVEL", "value_changed": True}]},
    }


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


def s14(replica: Replica) -> tuple[Any, Callable[[float], None]]:
    change, new_deployment = image_change("v2", at_s=0)
    replica.changes([change])

    def cluster(t: float) -> None:
        old = [pod(f"s14-web-6c8d9f7b5-{s}") for s in ("aaaaa", "bbbbb", "ccccc")]
        replica.objects(new_deployment, node("worker-1"), *old, *([bad_pod(t)] if t >= 10 else []))

    return change, cluster


def test_a_long_open_incident_under_heavy_change_traffic_reads_only_new_rows(tmp_path: Path) -> None:
    replica = Replica(tmp_path)
    try:
        change, cluster = s14(replica)
        counting = Counting(replica.store)
        replica.controller.store = counting  # type: ignore[assignment]
        for t in range(0, 136, STEP):
            cluster(t)
            assert replica.round(t) == "ok"
        (opened,) = replica.of("incident.opened")
        assert opened["opened_at"] == ts(135)
        incident_id = opened["id"]

        # 35 minutes of traffic (5,600 unrelated records): past the 30-minute lookback, so the
        # incident's window and the recent one part. The old loop read all of them every round.
        end = 135 + 140 * STEP
        n = 0
        full_rounds: list[int] = []
        changes = replica.controller._term.changes
        for t in range(150, end + 1, STEP):
            replica.store.add_changes([traffic(n + i, t) for i in range(TRAFFIC)])
            n += TRAFFIC
            counting.reset()
            full_before = changes.full_reads
            cluster(t)
            assert replica.round(t) == "ok"
            if changes.full_reads > full_before:  # every 5 minutes: the windows, by ts
                full_rounds.append(t)
                assert counting.since == 0
                # The recent window (30 minutes of traffic) plus the incident's window, never the
                # whole span since the incident opened (it was 10,000 rows every round).
                assert counting.between <= (LOOKBACK // STEP + 1) * TRAFFIC + 1, (t, counting.between)
            else:
                assert counting.since == TRAFFIC, (t, counting.since)  # only the rows inserted since
                assert counting.between == 0
            assert all(f.object_key is not None for f in counting.listed)  # latest-change lookups only
            assert len(changes) <= (LOOKBACK // STEP + 1) * TRAFFIC + 1  # the windows only
        assert full_rounds == list(range(300, end + 1, 300))  # every 5 minutes after the first (t = 0)

        # A record inserted now whose ts (managedFields) falls in the incident's window is linked.
        late = late_env_change(60)
        replica.store.add_changes([late])
        counting.reset()
        cluster(end + STEP)
        assert replica.round(end + STEP) == "ok"
        stored = replica.store.get_incident(incident_id)
        assert stored is not None
        assert stored["linked_changes"] == [late["id"], change.id]  # newest first
        assert stored["cause"]["change_id"] == change.id  # an env change is not an image trigger
        likely_cause = stored["likely_cause"]
        assert change.id in likely_cause

        # A new term reads the windows once more; the restored incident keeps its likely cause.
        updates_before = len(replica.of("incident.updated"))
        replica.start_term()
        counting.reset()
        cluster(end + 2 * STEP)
        assert replica.round(end + 2 * STEP) == "ok"
        assert counting.between <= (LOOKBACK // STEP + 1) * TRAFFIC + 2
        changed = {f for u in replica.of("incident.updated")[updates_before:] for f in u["fields"]}
        assert not changed & {"likely_cause", "cause", "linked_changes"}
        after = replica.store.get_incident(incident_id)
        assert after is not None
        assert after["likely_cause"] == likely_cause
        assert after["linked_changes"] == [late["id"], change.id]
        assert [i["id"] for i in replica.store.list_incidents(IncidentFilter(), limit=10).items] == [
            incident_id
        ]
    finally:
        replica.close()


# ---------------------------------------------------------------- the windows


T0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
LB = timedelta(minutes=30)


def minutes(m: float) -> datetime:
    return T0 + timedelta(minutes=m)


def test_windows_are_one_per_open_time_plus_the_recent_one_merged() -> None:
    now = minutes(600)
    assert windows(now, [], LB) == [(minutes(570), None)]
    assert windows(now, [minutes(100), minutes(120), minutes(400)], LB) == [
        (minutes(70), minutes(120)),  # 100 and 120 overlap
        (minutes(370), minutes(400)),
        (minutes(570), None),
    ]
    assert windows(now, [minutes(590)], LB) == [(minutes(560), None)]  # absorbed by the recent one
    old = now - MAX_AGE
    assert windows(now, [old - timedelta(minutes=5), old + timedelta(minutes=5)], LB) == [
        (old, old + timedelta(minutes=5)),  # clipped at 24 hours; an older open time is dropped
        (minutes(570), None),
    ]


class FakeHeads:
    """Change heads with explicit insert sequence numbers (some committed out of order)."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, dict[str, Any]]] = []
        self.calls: list[str] = []

    def add(self, seq: int, change_id: str, at: datetime) -> None:
        head = {
            "id": change_id,
            "ts": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "object": "apps/Deployment/shop/web",
            "op": "update",
            "category": "workload",
            "fields": [],
            "summary": [],
            "manager": None,
        }
        self.rows.append((seq, head))

    def max_change_seq(self) -> int:
        self.calls.append("max")
        return max((s for s, _ in self.rows), default=0)

    def change_heads_since(self, seq: int, *, limit: int) -> ChangeHeads:
        self.calls.append("since")
        rows = sorted((r for r in self.rows if r[0] > seq), key=lambda r: r[0])[:limit]
        return ChangeHeads([h for _, h in rows], rows[-1][0] if rows else seq, self.max_change_seq())

    def change_heads_between(
        self, from_ts: str, to_ts: str | None, *, limit: int, after: tuple[str, int] | None = None
    ) -> tuple[list[dict[str, Any]], tuple[str, int] | None]:
        self.calls.append("between")
        rows = sorted(
            (r for r in self.rows if r[1]["ts"] >= from_ts and (to_ts is None or r[1]["ts"] <= to_ts)),
            key=lambda r: (r[1]["ts"], r[0]),
        )
        if after is not None:
            rows = [r for r in rows if (r[1]["ts"], r[0]) > after]
        page = rows[:limit]
        last = page[-1] if len(page) == limit else None
        return [h for _, h in page], (last[1]["ts"], last[0]) if last is not None else None


def ids(views: list[Any]) -> set[str]:
    return {v.id for v in views}


def test_a_record_committed_out_of_insert_order_is_found_by_the_periodic_full_read() -> None:
    store = FakeHeads()
    cache = LinkChanges(LB)
    store.add(1, "a", minutes(0))
    store.add(3, "c", minutes(1))
    assert ids(cache.refresh(store, minutes(2), [])) == {"a", "c"}
    assert cache.full_reads == 1
    store.add(2, "b", minutes(1))  # an older leader's write commits after seq 3 was read
    store.add(4, "d", minutes(3))
    assert ids(cache.refresh(store, minutes(3), [])) == {"a", "c", "d"}  # incremental: b is behind
    assert cache.rows_read == 1
    assert ids(cache.refresh(store, minutes(7), [])) == {"a", "b", "c", "d"}  # 5 minutes on: full
    assert cache.full_reads == 2


def test_a_store_whose_highest_seq_went_back_is_read_in_full() -> None:
    store = FakeHeads()
    cache = LinkChanges(LB)
    store.add(5, "a", minutes(0))
    cache.refresh(store, minutes(1), [])
    store.rows = [(2, store.rows[0][1])]  # the store was emptied and refilled (rowids reused)
    store.add(3, "b", minutes(1))
    assert ids(cache.refresh(store, minutes(2), [])) == {"a", "b"}
    assert cache.full_reads == 2


def test_records_outside_every_window_are_dropped_and_the_cap_keeps_the_newest() -> None:
    store = FakeHeads()
    cache = LinkChanges(LB, max_records=3)
    for i in range(5):
        store.add(i + 1, f"r{i}", minutes(10 * i))  # ts 0, 10, 20, 30, 40
    # Open time 15 keeps [-15, 15]; now 45 keeps [15, ...): records 0, 10, 20, 30, 40 all fit.
    assert ids(cache.refresh(store, minutes(45), [minutes(15)])) == {"r2", "r3", "r4"}  # the newest 3
    assert cache.dropped == 2
    # The incident is gone: only the recent window [40, ...) stays.
    assert ids(cache.refresh(store, minutes(70), [])) == {"r4"}
