"""Store revision for incident analyses (revision 0007; api.md "Incident analyses").

Migration up and down on a populated store; the job's start (the incident link, reuse of the same
evidence, the per-incident and shared limits); controller re-saves that keep analysis links;
conditional updates, sweeps and interrupted jobs; provider-call counts; retention.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.repo import LimitError, Store

PREVIOUS, REVISION = "0006", "0007"
START = datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC)
INCIDENT = "i_0000000000000001"
OTHER = "i_0000000000000002"


def at(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def incident(n: int, analyses: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "id": f"i_{n:016x}",
        "entity": {"kind": "workload", "key": "apps/Deployment/s14/s14-web"},
        "state": "open",
        "opened_at": at(0),
        "resolved_at": None,
        "reopened_at": None,
        "last_signal_at": at(0),
        "type": "image_pull",
        "severity": "high",
        "likely_cause": "The image or tag doesn't exist",
        "cause": {"rule": "image_pull.not_found", "change_id": None, "confidence": 0.8},
        "affected": {"pods": 1, "nodes": [], "pod_keys": [], "workloads": []},
        "during_rollout": None,
        "triggers": [],
        "linked_changes": ["c_0000000000000001"],
        "linked_findings": [],
        "analyses": list(analyses),
    }


def call(n: int, *, analysis_id: str | None = None, suggestion_id: str | None = None) -> dict[str, Any]:
    return {
        "id": f"c_{n:016x}",
        "ts": at(n),
        "kind": "incident_analysis" if analysis_id else "remediation",
        "provider": "replay",
        "model": "m",
        "params": {},
        "prompt_sha256": "0" * 64,
        "prompt_redacted": "### system\n...",
        "response": "{}",
        "outcome": "ok",
        "latency_ms": 1,
        "suggestion_id": suggestion_id,
        "analysis_id": analysis_id,
    }


def start(store: Store, n: int, *, incident_id: str = INCIDENT, sha: str = "a" * 64, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "analysis_id": f"a_{n:016x}",
        "incident_id": incident_id,
        "provider": "replay",
        "model": "m",
        "prompt_version": "incident.v1",
        "prompt_sha256": sha,
        "trigger": "request",
        "requested_by": "token",
        "request_id": None,
        "owner": "replica-1",
        "pack": {
            "items": [{"id": "I1", "kind": "incident", "source": f"incident {incident_id}"}],
            "metadata": {},
        },
        "per_incident": 1,
        "concurrent": 4,
        "stale_before": "1970-01-01T00:00:00Z",
    }
    args.update(kw)
    return store.start_analysis(**args)


def start_remediation(store: Store, n: int) -> None:
    store.start_remediation(
        remediation_id=f"s_{n:016x}",
        finding_id=f"f_{n}",
        grounded=True,
        provider="replay",
        model="m",
        prompt_version="remediate.v1",
        requested_by="token",
        request_id=None,
        owner=None,
        per_finding=1,
        concurrent=99,
        stale_before="1970-01-01T00:00:00Z",
    )


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    s = Store(engine, clock=lambda: at(0))
    s.save_incidents([incident(1), incident(2)])
    return s


def test_the_analyses_revision_upgrades_a_populated_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, PREVIOUS)
    assert "analyses" not in inspect(engine).get_table_names()
    old = Store(engine, clock=lambda: at(0))
    with old._write("seed") as session:  # an incident and a provider call written by revision 0006 code
        from sqlalchemy import text

        session.execute(
            text(
                "INSERT INTO incidents (id, entity_kind, entity_key, namespace, state, type, severity, "
                "opened_at, last_signal_at, likely_cause, cause, affected, trigger_count, created_at, "
                "updated_at) VALUES (:id, 'workload', 'apps/Deployment/s14/s14-web', 's14', 'open', "
                "'image_pull', 'high', :ts, :ts, 'The image or tag doesn''t exist', :cause, :affected, 0, "
                ":ts, :ts)"
            ),
            {
                "id": INCIDENT,
                "ts": at(0),
                "cause": '{"rule": "image_pull.not_found", "change_id": null, "confidence": 0.8}',
                "affected": '{"pods": 1, "nodes": [], "pod_keys": [], "workloads": []}',
            },
        )
        session.execute(
            text(
                "INSERT INTO incident_links (incident_id, kind, ref, position) VALUES "
                "(:id, 'change', 'c_0000000000000001', 0), (:id, 'analysis', 'a_00000000000000aa', 0)"
            ),
            {"id": INCIDENT},
        )
        session.execute(
            text(
                "INSERT INTO provider_calls (id, ts, kind, provider, model, params, prompt_sha256, "
                "prompt_redacted, outcome, latency_ms) VALUES ('c_1', :ts, 'remediation', 'p', 'm', '{}', "
                "'x', 'prompt', 'ok', 1)"
            ),
            {"ts": at(1)},
        )

    upgrade(engine, REVISION)
    assert current_revision(engine) == REVISION
    assert "analyses" in inspect(engine).get_table_names()
    assert {i["name"] for i in inspect(engine).get_indexes("analyses")} == {
        "ix_analyses_incident",
        "ix_analyses_pack",
        "ix_analyses_state",
        "ix_analyses_completed",
    }
    assert "analysis_id" in {c["name"] for c in inspect(engine).get_columns("provider_calls")}
    assert "ix_provider_calls_analysis" in {i["name"] for i in inspect(engine).get_indexes("provider_calls")}
    upgrade(engine)  # today's models read the columns later revisions add (0012: incidents.maintenance)
    store = Store(engine, clock=lambda: at(0))
    [kept] = store.list_provider_calls()
    assert (kept["id"], kept["analysis_id"]) == ("c_1", None)  # earlier rows survive
    assert store.get_incident(INCIDENT)["analyses"] == ["a_00000000000000aa"]  # type: ignore[index]
    start(store, 1)
    store.add_provider_calls([call(2, analysis_id="a_0000000000000001")])

    downgrade(engine, PREVIOUS)
    assert current_revision(engine) == PREVIOUS
    assert "analyses" not in inspect(engine).get_table_names()
    assert "analysis_id" not in {c["name"] for c in inspect(engine).get_columns("provider_calls")}
    assert {i["name"] for i in inspect(engine).get_indexes("provider_calls")} >= {
        "ux_provider_calls_id",
        "ix_provider_calls_ts",
        "ix_provider_calls_suggestion",
    }
    upgrade(engine, REVISION)
    assert Store(engine).get_analysis("a_0000000000000001") is None  # recreated empty
    upgrade(engine)  # today's models read the columns later revisions add (0014: provider_calls.fix_id)
    assert len(Store(engine).list_provider_calls()) == 2
    upgrade(engine)  # idempotent at head


def test_a_new_analysis_is_queued_and_linked_to_its_incident(store: Store) -> None:
    doc, swept, reused = start(store, 1)
    assert (swept, reused) == ([], False)
    assert {k: doc[k] for k in ("id", "incident_id", "state", "outcome", "trigger", "pack_sha256")} == {
        "id": "a_0000000000000001",
        "incident_id": INCIDENT,
        "state": "queued",
        "outcome": None,
        "trigger": "request",
        "pack_sha256": "a" * 64,
    }
    assert doc["pack"]["items"][0]["id"] == "I1"
    assert (doc["analysis"], doc["checks"], doc["provider_calls"]) == (None, None, 0)
    assert store.get_analysis(doc["id"]) == doc
    assert store.get_incident(INCIDENT)["analyses"] == [doc["id"]]  # type: ignore[index]


def test_the_same_evidence_is_reused_and_failed_or_rejected_ones_are_not(store: Store) -> None:
    first, _, _ = start(store, 1)
    again, _, reused = start(store, 2)
    assert (again["id"], reused) == (first["id"], True)  # queued, same hash: no second job
    store.update_analysis(first["id"], state="completed", outcome="ok", completed_at=at(1))
    assert start(store, 3)[0]["id"] == first["id"]
    assert start(store, 4, model="other")[2] is False  # another model is another analysis
    store.update_analysis("a_0000000000000004", state="completed", outcome="rejected", completed_at=at(1))
    assert start(store, 5, model="other")[2] is False  # a rejected answer is retried
    store.update_analysis("a_0000000000000005", state="failed", error="timeout: x", completed_at=at(1))
    assert start(store, 6, model="other")[2] is False  # so is a failed one
    assert store.get_incident(INCIDENT)["analyses"] == [  # type: ignore[index]
        "a_0000000000000001",
        "a_0000000000000004",
        "a_0000000000000005",
        "a_0000000000000006",
    ]


def test_limits_per_incident_and_shared_with_remediation_jobs(store: Store) -> None:
    start(store, 1)
    with pytest.raises(LimitError) as per:
        start(store, 2, sha="b" * 64)  # other evidence while one runs
    assert (per.value.kind, per.value.active) == ("per_incident", ["a_0000000000000001"])
    start_remediation(store, 1)
    with pytest.raises(LimitError) as total:
        start(store, 3, incident_id=OTHER, concurrent=2)
    assert total.value.kind == "concurrent"
    assert set(total.value.active) == {"a_0000000000000001", "s_0000000000000001"}
    # ... and the other way round: an active analysis counts toward a remediation's limit.
    with pytest.raises(LimitError) as remediation:
        store.start_remediation(
            remediation_id="s_0000000000000002",
            finding_id="f_2",
            grounded=True,
            provider="replay",
            model="m",
            prompt_version="remediate.v1",
            requested_by="token",
            request_id=None,
            owner=None,
            per_finding=1,
            concurrent=2,
            stale_before="1970-01-01T00:00:00Z",
        )
    assert remediation.value.kind == "concurrent"


def test_a_controller_re_save_never_drops_analysis_links(store: Store) -> None:
    start(store, 1)
    store.save_incidents([{**incident(1), "severity": "critical"}])  # the controller knows no analyses
    doc = store.get_incident(INCIDENT)
    assert doc is not None
    assert (doc["severity"], doc["analyses"]) == ("critical", ["a_0000000000000001"])
    store.save_incidents([incident(1, analyses=("a_0000000000000009",))])
    assert store.get_incident(INCIDENT)["analyses"] == [  # type: ignore[index]
        "a_0000000000000001",
        "a_0000000000000009",
    ]


def test_updates_are_conditional_and_sweeps_fail_jobs_as_interrupted(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "s.db")
    upgrade(engine)
    early = Store(engine, clock=lambda: at(0))
    early.save_incidents([incident(1), incident(2)])
    start(early, 1)
    start(early, 2, incident_id=OTHER)
    late = Store(engine, clock=lambda: at(60))
    with pytest.raises(TypeError):
        late.update_analysis("a_0000000000000001", prompt_sha256="x")
    swept = late.sweep_analyses(stale_before=at(30))
    assert {(d["id"], d["state"], d["error"]) for d in swept} == {
        ("a_0000000000000001", "failed", "interrupted"),
        ("a_0000000000000002", "failed", "interrupted"),
    }
    assert late.update_analysis("a_0000000000000001", state="completed") is None  # never flips back
    _, swept_on_start, _ = start(late, 3, sha="c" * 64, stale_before=at(30))
    assert swept_on_start == []
    assert [
        d["id"] for d in late.fail_active_analyses(["a_0000000000000003"], "interrupted: core stopped")
    ] == ["a_0000000000000003"]
    assert late.get_analysis("a_0000000000000003")["error"] == "interrupted: core stopped"  # type: ignore[index]
    assert late.fail_active_analyses([], "x") == []


def test_provider_calls_are_counted_on_their_analysis(store: Store) -> None:
    start(store, 1)
    store.add_provider_calls(
        [call(1, analysis_id="a_0000000000000001"), call(2, analysis_id="a_0000000000000001"), call(3)]
    )
    assert store.get_analysis("a_0000000000000001")["provider_calls"] == 2  # type: ignore[index]
    rows = store.list_provider_calls(analysis_id="a_0000000000000001")
    assert [(r["kind"], r["analysis_id"], r["suggestion_id"]) for r in rows] == [
        ("incident_analysis", "a_0000000000000001", None)
    ] * 2


def test_retention_removes_finished_analyses_with_their_link(store: Store) -> None:
    start(store, 1)
    start(store, 2, incident_id=OTHER)
    store.update_analysis("a_0000000000000001", state="completed", outcome="ok", completed_at=at(0))
    assert store.prune_analyses(90, now=START + timedelta(days=30)) == 0
    assert store.prune_analyses(90, now=START + timedelta(days=91)) == 1  # the active one stays
    assert store.get_analysis("a_0000000000000001") is None
    assert store.get_analysis("a_0000000000000002") is not None
    assert store.get_incident(INCIDENT)["analyses"] == []  # type: ignore[index]
    assert store.get_incident(OTHER)["analyses"] == ["a_0000000000000002"]  # type: ignore[index]
    assert [d["id"] for d in store.list_analyses(OTHER)] == ["a_0000000000000002"]
