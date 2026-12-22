"""The incident loop's change reads (`Store.max_change_seq`, `change_heads_since`,
`change_heads_between`; data-formats §9, "Change records for linking").

- incremental reads go by insert order, page by page, and return the highest sequence number, even
  for a record whose `ts` is older than records inserted before it;
- window reads go by `ts` with a keyset, with and without an upper bound;
- only the fields linking reads come back: never the diff.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

T0 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC)
HEAD_KEYS = {"id", "ts", "object", "op", "category", "fields", "summary", "manager", "actor"}


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def change(n: int, ts_s: float, *, obj: str = "apps/Deployment/shop/web") -> dict[str, Any]:
    return {
        "id": f"c_{n:030x}",
        "ts": at(ts_s),
        "object": obj,
        "op": "update",
        "actor": "user",
        "manager": "kubectl-set",
        "category": "workload",
        "summary": [f"image changed {n}"],
        "fields": ["spec.template.spec.containers[app].image"],
        "diff": {"ops": [{"op": "replace", "path": "/x", "value": "canary-secret", "before": "b"}]},
    }


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=lambda: at(0))


def test_an_empty_store_has_sequence_zero(store: Store) -> None:
    assert store.max_change_seq() == 0
    heads = store.change_heads_since(0, limit=10)
    assert (heads.items, heads.last, heads.top) == ([], 0, 0)


def test_incremental_reads_follow_insert_order_not_ts(store: Store) -> None:
    store.add_changes([change(1, 100), change(2, 200)])
    top = store.max_change_seq()
    store.add_changes([change(3, 50)])  # inserted later, with an older ts (managedFields time)
    heads = store.change_heads_since(top, limit=10)
    assert [h["id"] for h in heads.items] == [change(3, 50)["id"]]
    assert heads.last == heads.top == store.max_change_seq() == top + 1
    assert store.change_heads_since(heads.last, limit=10).items == []


def test_incremental_reads_page_and_return_only_linking_fields(store: Store) -> None:
    store.add_changes([change(n, n) for n in range(1, 8)])
    seen: list[str] = []
    cursor = 0
    pages = 0
    while True:
        heads = store.change_heads_since(cursor, limit=3)
        pages += 1
        seen += [h["id"] for h in heads.items]
        assert all(set(h) == HEAD_KEYS for h in heads.items)
        assert heads.top == 7
        cursor = heads.last
        if len(heads.items) < 3:
            break
    assert pages == 3
    assert seen == [change(n, n)["id"] for n in range(1, 8)]
    first = store.change_heads_since(0, limit=1).items[0]
    assert first == {
        "id": change(1, 1)["id"],
        "ts": at(1),
        "object": "apps/Deployment/shop/web",
        "op": "update",
        "category": "workload",
        "fields": ["spec.template.spec.containers[app].image"],
        "summary": ["image changed 1"],
        "manager": "kubectl-set",
        "actor": "user",  # planned maintenance counts a user's cordon (data-formats §9)
    }
    assert "canary-secret" not in repr(first)  # the diff is never read


def test_window_reads_go_by_ts_with_a_keyset(store: Store) -> None:
    store.add_changes([change(n, 10 * n) for n in range(1, 11)])  # ts 10 .. 100
    store.add_changes([change(11, 40)])  # same ts as #4, inserted later
    items, after = store.change_heads_between(at(30), at(60), limit=10)
    assert [i["ts"] for i in items] == [at(30), at(40), at(40), at(50), at(60)]
    assert [i["id"] for i in items][1:3] == [change(4, 40)["id"], change(11, 40)["id"]]  # then seq
    assert after is None

    paged: list[str] = []
    after_key = None
    while True:
        page, after_key = store.change_heads_between(at(30), None, limit=2, after=after_key)
        paged += [i["id"] for i in page]
        if after_key is None:
            break
    expected = [change(n, 10 * n)["id"] for n in (3, 4)] + [change(11, 40)["id"]]
    expected += [change(n, 10 * n)["id"] for n in range(5, 11)]
    assert paged == expected  # no upper bound: every record from 30 on, each once
