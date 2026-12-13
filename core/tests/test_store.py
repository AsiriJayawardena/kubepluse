"""Findings store: Alembic migrations on a temp SQLite, finding lifecycle, pagination, retention."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect

from kubepulse.store.db import current_revision, downgrade, head_revision, sqlite_engine, upgrade
from kubepulse.store.models import Base
from kubepulse.store.repo import CursorError, FindingFilter, Store, decode_cursor, encode_cursor

TABLES = {"assessments", "findings", "snapshots", "audit"}


def ticking_clock() -> Any:
    counter = itertools.count()
    return lambda: f"2026-12-13T10:{next(counter) // 60:02d}:{next(counter) % 60:02d}Z"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=ticking_clock())


def finding(fid: str, severity: str = "high", kb_id: str = "kb-a", name: str = "obj", **extra: Any) -> dict[str, Any]:
    return {
        "id": fid,
        "kb_id": kb_id,
        "phase": "pre-change",
        "category": "label_removed",
        "severity": severity,
        "confidence": 0.9,
        "object": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": extra.pop("namespace", "shop"), "name": name},
        "field": "spec.template",
        "evidence": {"detail": "x"},
        "message": extra.pop("message", f"{name} breaks"),
        "remediation_hint": None,
        "sources": ["https://example.invalid/a"],
        "snapshot_id": "0123456789abcdef",
        "current_version": "1.23",
        "target_version": "1.24",
        "kb_version": "kb-test",
        "created_at": "2026-12-13T10:00:00Z",
        **extra,
    }


# ---------------------------------------------------------------- migrations


def test_upgrade_creates_tables_and_downgrade_removes_them(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    assert current_revision(engine) is None
    upgrade(engine)
    assert current_revision(engine) == head_revision() == "0001"
    assert TABLES <= set(inspect(engine).get_table_names())
    upgrade(engine)  # idempotent
    downgrade(engine, "base")
    assert current_revision(engine) is None
    assert not TABLES & set(inspect(engine).get_table_names())
    upgrade(engine)
    assert TABLES <= set(inspect(engine).get_table_names())


def test_migrated_schema_matches_the_models(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []


def test_sqlite_runs_in_wal_mode(store: Store) -> None:
    with store.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"


# ---------------------------------------------------------------- findings lifecycle


def test_rerun_dedupes_resolves_and_reopens(store: Store) -> None:
    first = store.record_run("ua-1", [finding("f_a"), finding("f_b", severity="critical")])
    assert {f["id"] for f in first.created} == {"f_a", "f_b"}
    assert first.resolved == [] and first.reopened == []

    again = store.record_run("ua-1", [finding("f_a"), finding("f_b", severity="critical")])
    assert again.created == [] and again.updated == 2

    gone = store.record_run("ua-1", [finding("f_a")])
    assert [f["id"] for f in gone.resolved] == ["f_b"]
    resolved = store.get_finding("f_b")
    assert resolved is not None
    assert resolved["status"] == "resolved" and resolved["resolved_at"]

    back = store.record_run("ua-1", [finding("f_a"), finding("f_b", severity="critical")])
    assert [f["id"] for f in back.reopened] == ["f_b"]
    detail = store.get_finding("f_b")
    assert detail is not None
    assert detail["status"] == "open" and detail["resolved_at"] is None
    assert [h["event"] for h in detail["history"]] == ["created", "resolved", "reopened"]
    assert detail["first_seen"] < detail["last_seen"]


def test_other_assessments_findings_are_not_resolved(store: Store) -> None:
    store.record_run("ua-a", [finding("f_a")])
    outcome = store.record_run("ua-b", [finding("f_b")])
    assert outcome.resolved == []
    a = store.get_finding("f_a")
    assert a is not None and a["status"] == "open"
    # A shared finding moves to the assessment that saw it last.
    store.record_run("ua-b", [finding("f_a"), finding("f_b")])
    moved = store.get_finding("f_a")
    assert moved is not None and moved["assessment_id"] == "ua-b"


def test_list_filters_and_counts(store: Store) -> None:
    store.record_run(
        "ua-1",
        [
            finding("f_1", "critical", "kb-a", "web"),
            finding("f_2", "high", "kb-b", "api", message="Uses REMOVED api"),
            finding("f_3", "low", "kb-c", "db", namespace=None),
        ],
    )
    assert store.severity_counts() == {"critical": 1, "high": 1, "medium": 0, "low": 1, "info": 0}
    ids = lambda flt: [f["id"] for f in store.list_findings(flt, limit=50).items]  # noqa: E731
    assert ids(FindingFilter()) == ["f_1", "f_2", "f_3"]  # severity desc
    assert ids(FindingFilter(severity=("high", "low"))) == ["f_2", "f_3"]
    assert ids(FindingFilter(kb_id="kb-a")) == ["f_1"]
    assert ids(FindingFilter(namespace="")) == ["f_3"]
    assert ids(FindingFilter(namespace="shop")) == ["f_1", "f_2"]
    assert ids(FindingFilter(kind="Deployment")) == ["f_1", "f_2", "f_3"]
    assert ids(FindingFilter(q="removed")) == ["f_2"]
    assert ids(FindingFilter(q="%")) == []
    assert ids(FindingFilter(status="resolved")) == []
    assert ids(FindingFilter(status=None, assessment_id="ua-1")) == ["f_1", "f_2", "f_3"]


def test_keyset_pagination_walks_every_finding_once(store: Store) -> None:
    docs = [finding(f"f_{i:02d}", sev, f"kb-{i % 3}", f"o{i}") for i, sev in zip(range(23), itertools.cycle(["high", "low", "critical", "info"]), strict=False)]
    store.record_run("ua-1", docs)
    seen: list[str] = []
    cursor = None
    while True:
        page = store.list_findings(FindingFilter(), limit=5, cursor=cursor)
        seen.extend(f["id"] for f in page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert sorted(seen) == sorted(d["id"] for d in docs)
    assert len(seen) == len(set(seen))
    full = [f["id"] for f in store.list_findings(FindingFilter(), limit=500).items]
    assert seen == full


def test_cursor_round_trip_and_rejection() -> None:
    assert decode_cursor(encode_cursor([3, "kb", "k", "f_1"]), 4) == [3, "kb", "k", "f_1"]
    for bad in ("!!!", encode_cursor([1, 2]), encode_cursor([{"a": 1}, 1, 1, 1]), "eyJh"):
        with pytest.raises(CursorError):
            decode_cursor(bad, 4)


# ---------------------------------------------------------------- assessments, snapshots, audit


def test_assessment_upsert_and_list(store: Store) -> None:
    store.upsert_assessment("ua-1", target_version="1.24", phase="Pending")
    store.upsert_assessment("ua-2", target_version="1.25", phase="Pending")
    store.upsert_assessment("ua-1", phase="Completed", completed_at="2026-12-13T11:00:00Z", summary={"critical": 1})
    page = store.list_assessments(limit=1)
    assert [a["id"] for a in page.items] == ["ua-2"]
    assert page.next_cursor is not None
    rest = store.list_assessments(limit=5, cursor=page.next_cursor)
    assert [a["id"] for a in rest.items] == ["ua-1"]
    latest = store.latest_assessment()
    assert latest is not None and latest["id"] == "ua-1"
    assert latest["summary"] == {"critical": 1, "high": 0, "medium": 0, "low": 0, "info": 0}
    with pytest.raises(TypeError):
        store.upsert_assessment("ua-1", nonsense=1)


def test_snapshot_rows_and_pruning(store: Store) -> None:
    for i in range(5):
        meta = {"id": f"{i:016x}", "source": "informer", "collected_at": f"2026-12-13T10:00:0{i}Z", "resource_counts": {"pods": i}}
        store.add_snapshot(meta, trigger="scheduled", path=f"snapshots/{i:016x}", nodefacts_count=0)
    removed = store.prune_snapshots(2)
    assert removed == [f"snapshots/{i:016x}" for i in (2, 1, 0)]
    assert [s["id"] for s in store.list_snapshots(limit=10).items] == [f"{4:016x}", f"{3:016x}"]
    found = store.get_snapshot(f"{4:016x}")
    assert found is not None and found[0]["object_count"] == 4


def test_audit_retention(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "a.db")
    upgrade(engine)
    stamps = iter(["2026-01-01T00:00:00Z", "2026-12-12T00:00:00Z"])
    store = Store(engine, clock=lambda: next(stamps))
    store.add_audit(actor="token", action="assessment.create", target="UpgradeAssessment/x", request_id="r1")
    store.add_audit(actor="token", action="assessment.create", target="UpgradeAssessment/y", request_id="r2")
    removed = store.prune_audit(90, now=datetime(2026, 12, 13, tzinfo=UTC))
    assert removed == 1
    assert [a["target"] for a in store.list_audit()] == ["UpgradeAssessment/y"]
