"""Store revision 0003: remediation jobs and the provider-call audit log (data-formats §6, api.md)."""

from __future__ import annotations

import itertools
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, text

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.repo import (
    REMEDIATION_START_LOCK,
    CursorError,
    LimitError,
    Store,
    lock_remediation_starts,
)

NEW_TABLES = {"remediations", "provider_calls"}


def clock() -> Any:
    counter = itertools.count()
    return lambda: f"2026-12-16T10:{next(counter) // 60:02d}:{next(counter) % 60:02d}Z"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=clock())


def start(store: Store, job_id: str, finding_id: str = "f_a", **limits: Any) -> dict[str, Any]:
    doc, _ = store.start_remediation(
        remediation_id=job_id,
        finding_id=finding_id,
        grounded=True,
        provider="replay",
        model="m",
        prompt_version="remediate.v1",
        requested_by="token",
        request_id="rid",
        owner="core-0",
        per_finding=limits.get("per_finding", 1),
        concurrent=limits.get("concurrent", 4),
        stale_before=limits.get("stale_before", "2000-01-01T00:00:00Z"),
    )
    return doc


def call(call_id: str, ts: str, suggestion_id: str | None = "s_1", **extra: Any) -> dict[str, Any]:
    return {
        "id": call_id,
        "ts": ts,
        "kind": "remediation",
        "provider": "openai-compatible",
        "model": "m",
        "params": {"temperature": 0.2, "seed": None, "attempt": 1},
        "prompt_sha256": "a" * 64,
        "prompt_redacted": "### user\nHOST_1",
        "response": "{}",
        "outcome": "ok",
        "error": None,
        "latency_ms": 12,
        "tokens_in": 10,
        "tokens_out": 2,
        "cost_usd": None,
        "suggestion_id": suggestion_id,
        **extra,
    }


# ---------------------------------------------------------------- migration


def test_v0003_upgrades_a_populated_v0002_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0002")
    assert not NEW_TABLES & set(inspect(engine).get_table_names())
    old = Store(engine, clock=clock())
    old.add_audit(actor="token", action="assessment.create")

    upgrade(engine, "0003")
    assert current_revision(engine) == "0003"
    assert set(inspect(engine).get_table_names()) >= NEW_TABLES
    assert {i["name"] for i in inspect(engine).get_indexes("remediations")} == {
        "ix_remediations_finding",
        "ix_remediations_state",
        "ix_remediations_completed",
    }
    assert {i["name"] for i in inspect(engine).get_indexes("provider_calls")} == {
        "ux_provider_calls_id",
        "ix_provider_calls_ts",
        "ix_provider_calls_suggestion",
    }
    # Today's store code runs at head (start_remediation also counts incident analyses, revision 0007).
    upgrade(engine)
    store = Store(engine, clock=clock())
    start(store, "s_1")
    store.add_provider_calls([call("c_1", "2026-12-16T10:00:00Z")])
    assert len(store.list_audit()) == 1  # data from earlier revisions survives

    downgrade(engine, "0002")
    assert current_revision(engine) == "0002"
    assert not NEW_TABLES & set(inspect(engine).get_table_names())
    assert len(store.list_audit()) == 1
    upgrade(engine)
    assert store.get_remediation("s_1") is None  # recreated empty
    upgrade(engine)  # idempotent


def test_v0015_keeps_earlier_jobs_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0014")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO remediations (id, finding_id, state, grounded, provider, model, prompt_version, "
                "requested_by, provider_calls, created_at, updated_at) VALUES ('s_1', 'f_a', 'completed', 1, "
                "'replay', 'm', 'remediate.v1', 'token', 1, :ts, :ts)"
            ),
            {"ts": "2026-12-30T10:00:00Z"},
        )
    upgrade(engine, "0015")
    store = Store(engine)
    earlier = store.get_remediation("s_1")
    assert earlier is not None
    assert (earlier["state"], earlier["tries"]) == ("completed", None)
    assert store.remediation_tries("s_1") == []
    downgrade(engine, "0014")
    assert "tries" not in {c["name"] for c in inspect(engine).get_columns("remediations")}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM remediations")).scalar() == 1


def test_every_try_is_kept_and_the_job_says_how_many(store: Store) -> None:
    start(store, "s_1")
    tries = [{"try": 1, "counts": False, "suggestion": {"id": "s_1"}}, {"try": 2, "counts": True}]
    doc = store.update_remediation("s_1", tries=tries[:1])
    assert doc is not None
    assert doc["tries"] == 1
    doc = store.update_remediation("s_1", state="completed", tries=tries)
    assert doc is not None
    assert doc["tries"] == 2
    assert store.remediation_tries("s_1") == tries
    assert store.remediation_tries("s_unknown") == []


# ---------------------------------------------------------------- jobs and limits


def test_job_lifecycle_and_finding_listing(store: Store) -> None:
    doc = start(store, "s_1")
    assert doc["state"] == "queued"
    assert doc["provider_calls"] == 0
    assert doc["suggestion"] is None
    running = store.update_remediation("s_1", state="running", started_at="2026-12-16T10:01:00Z")
    assert running is not None
    assert running["state"] == "running"
    store.update_remediation(
        "s_1",
        state="completed",
        valid=True,
        suggestion={"id": "s_1"},
        validation={"valid": True},
        pack={"items": [], "metadata": {}},
        completed_at="2026-12-16T10:02:00Z",
    )
    got = store.get_remediation("s_1")
    assert got is not None
    assert got["state"] == "completed"
    assert got["validation"] == {"valid": True}
    start(store, "s_2", per_finding=2)
    assert [r["id"] for r in store.list_remediations("f_a")] == ["s_2", "s_1"]
    assert store.list_remediations("f_other") == []
    assert store.update_remediation("s_missing", state="failed") is None
    with pytest.raises(TypeError):
        store.update_remediation("s_1", bogus=1)


def test_per_finding_and_concurrent_limits(store: Store) -> None:
    start(store, "s_1", "f_a", concurrent=2)
    with pytest.raises(LimitError) as info:
        start(store, "s_2", "f_a", concurrent=2)
    assert info.value.kind == "per_finding"
    assert info.value.active == ["s_1"]
    start(store, "s_3", "f_b", concurrent=2)
    with pytest.raises(LimitError) as info:
        start(store, "s_4", "f_c", concurrent=2)
    assert info.value.kind == "concurrent"
    assert sorted(info.value.active) == ["s_1", "s_3"]
    # A finished job frees its slot.
    store.update_remediation("s_1", state="completed", completed_at="2026-12-16T11:00:00Z")
    start(store, "s_5", "f_a", concurrent=2)


def test_stale_jobs_are_failed_as_interrupted_before_counting(store: Store) -> None:
    start(store, "s_1", "f_a")
    doc, swept = store.start_remediation(
        remediation_id="s_2",
        finding_id="f_a",
        grounded=True,
        provider="replay",
        model="m",
        prompt_version="remediate.v1",
        requested_by="token",
        request_id=None,
        owner=None,
        per_finding=1,
        concurrent=4,
        stale_before="2099-01-01T00:00:00Z",
    )
    assert [s["id"] for s in swept] == ["s_1"]
    assert swept[0]["state"] == "failed"
    assert swept[0]["error"] == "interrupted"
    assert doc["state"] == "queued"


def test_fail_active_only_touches_active_jobs(store: Store) -> None:
    start(store, "s_1", "f_a")
    start(store, "s_2", "f_b")
    store.update_remediation("s_2", state="completed", completed_at="2026-12-16T11:00:00Z")
    failed = store.fail_active_remediations(["s_1", "s_2"], "interrupted: core stopped")
    assert [f["id"] for f in failed] == ["s_1"]
    second = store.get_remediation("s_2")
    assert second is not None
    assert second["state"] == "completed"
    assert store.fail_active_remediations([], "x") == []


# ---------------------------------------------------------------- provider calls and the audit page


def test_provider_calls_are_counted_on_their_job(store: Store) -> None:
    start(store, "s_1")
    store.add_provider_calls(
        [
            call("c_1", "2026-12-16T10:00:00Z", outcome="http_429", response=None, error="HTTP 429"),
            call("c_2", "2026-12-16T10:00:05Z"),
        ]
    )
    store.add_provider_calls([call("c_3", "2026-12-16T10:00:09Z", suggestion_id=None)])
    store.add_provider_calls([])
    job = store.get_remediation("s_1")
    assert job is not None
    assert job["provider_calls"] == 2
    calls = store.list_provider_calls(suggestion_id="s_1")
    assert [c["id"] for c in calls] == ["c_1", "c_2"]
    assert calls[0]["outcome"] == "http_429"
    assert calls[0]["response"] is None
    assert calls[1]["prompt_redacted"] == "### user\nHOST_1"


def test_audit_page_merges_actions_and_calls_and_walks_every_item_once(store: Store) -> None:
    for i in range(5):
        store.add_audit(actor="token", action=f"a{i}")  # clock: ticks every call
    store.add_provider_calls([call(f"c_{i}", f"2026-12-16T10:00:0{i}Z") for i in range(5)])
    everything = store.audit_page(from_ts=None, to_ts=None, types=(), limit=500).items
    assert len(everything) == 10
    keys = [(item["ts"], item["type"], item["ref"]) for item in everything]
    assert [k[0] for k in keys] == sorted((k[0] for k in keys), reverse=True)
    walked: list[tuple[str, str, str]] = []
    cursor = None
    while True:
        page = store.audit_page(from_ts=None, to_ts=None, types=(), limit=3, cursor=cursor)
        walked.extend((i["ts"], i["type"], i["ref"]) for i in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert walked == keys
    calls_only = store.audit_page(from_ts=None, to_ts=None, types=("provider_call",), limit=50).items
    assert {i["type"] for i in calls_only} == {"provider_call"}
    assert all(i["action"] is None and i["provider_call"]["id"] == i["ref"] for i in calls_only)
    window = store.audit_page(
        from_ts="2026-12-16T10:00:01Z", to_ts="2026-12-16T10:00:03Z", types=(), limit=50
    )
    assert all("2026-12-16T10:00:01Z" <= i["ts"] <= "2026-12-16T10:00:03Z" for i in window.items)
    with pytest.raises(CursorError):
        store.audit_page(from_ts=None, to_ts=None, types=(), limit=5, cursor="bm90IGEgY3Vyc29y")


# ---------------------------------------------------------------- retention and timeline


def test_retention_prunes_old_calls_and_finished_jobs_only(store: Store) -> None:
    start(store, "s_old", "f_a")
    store.update_remediation("s_old", state="failed", completed_at="2026-01-01T00:00:00Z")
    start(store, "s_active", "f_b")
    start(store, "s_new", "f_c")
    store.update_remediation("s_new", state="completed", completed_at="2026-12-16T09:00:00Z")
    store.add_provider_calls([call("c_old", "2026-01-01T00:00:00Z"), call("c_new", "2026-12-16T09:00:00Z")])
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    assert store.prune_provider_calls(90, now=now) == 1
    assert store.prune_remediations(90, now=now) == 1
    assert store.get_remediation("s_old") is None
    assert store.get_remediation("s_active") is not None
    assert store.get_remediation("s_new") is not None
    assert [c["id"] for c in store.list_provider_calls()] == ["c_new"]


def test_timeline_lists_finished_jobs_with_the_finding_object(store: Store) -> None:
    store.record_run(
        "ua-1",
        [
            {
                "id": "f_a",
                "kb_id": "kb-a",
                "severity": "high",
                "object": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"},
                "evidence": {},
                "message": "m",
                "sources": [],
            }
        ],
    )
    start(store, "s_1", "f_a")
    store.update_remediation("s_1", state="completed", completed_at="2026-12-16T10:30:00Z")
    start(store, "s_2", "f_gone")
    store.update_remediation("s_2", state="failed", completed_at="2026-12-16T10:40:00Z")
    start(store, "s_3", "f_b")  # still queued: not on the timeline
    rows = store.timeline_remediations(
        from_ts="2026-12-16T00:00:00Z", to_ts="2026-12-16T23:59:59Z", after=None, limit=10
    )
    assert [(doc["id"], key) for doc, key in rows] == [("s_2", None), ("s_1", "apps/Deployment/shop/web")]


# ---------------------------------------------------------------- stale jobs (review finding 5)


def test_a_swept_job_never_flips_back(store: Store) -> None:
    start(store, "s_1")
    store.update_remediation("s_1", state="running")
    [swept] = store.sweep_remediations(stale_before=None)
    assert (swept["id"], swept["state"], swept["error"]) == ("s_1", "failed", "interrupted")
    # The job's own process finishes late: its result must not overwrite the interruption.
    assert store.update_remediation("s_1", state="completed", valid=True) is None
    job = store.get_remediation("s_1")
    assert job is not None
    assert (job["state"], job["error"]) == ("failed", "interrupted")


def test_a_sweep_with_a_cutoff_keeps_recent_jobs(store: Store) -> None:
    start(store, "s_old")  # the clock fixture: 2026-12-16T10:00...
    assert store.sweep_remediations(stale_before="2000-01-01T00:00:00Z") == []
    assert [d["id"] for d in store.sweep_remediations(stale_before="2030-01-01T00:00:00Z")] == ["s_old"]
    assert store.sweep_remediations(stale_before=None) == []  # finished jobs are never swept again


def test_single_writer_is_sqlite(store: Store) -> None:
    assert store.single_writer is True


# ---------------------------------------------------------------- limits under concurrency (finding 13)


def test_concurrent_starts_never_exceed_the_limits(store: Store) -> None:
    outcomes: list[str] = []
    barrier = threading.Barrier(16)

    def attempt(number: int) -> None:
        barrier.wait()
        try:
            start(store, f"s_{number}", "f_same", per_finding=1, concurrent=4)
            outcomes.append("started")
        except LimitError as exc:
            outcomes.append(exc.kind)

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert outcomes.count("started") == 1
    assert outcomes.count("per_finding") == 15
    assert len(store.list_remediations("f_same")) == 1


class _Dialect:
    def __init__(self, name: str) -> None:
        self.name = name


class _Session:
    """Records statements; stands in for a session bound to a given dialect."""

    def __init__(self, dialect: str) -> None:
        self.dialect = _Dialect(dialect)
        self.executed: list[tuple[str, Any]] = []

    def get_bind(self) -> Any:
        return self

    def execute(self, statement: Any, params: Any = None) -> None:
        self.executed.append((str(statement), params))


def test_starts_take_a_transaction_advisory_lock_on_postgres_only() -> None:
    postgres = _Session("postgresql")
    lock_remediation_starts(postgres)  # type: ignore[arg-type]
    assert postgres.executed == [("SELECT pg_advisory_xact_lock(:key)", {"key": REMEDIATION_START_LOCK})]
    sqlite = _Session("sqlite")
    lock_remediation_starts(sqlite)  # type: ignore[arg-type]
    assert sqlite.executed == []
