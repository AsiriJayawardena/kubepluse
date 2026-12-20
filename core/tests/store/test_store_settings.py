"""Runtime settings overrides in the store (revision 0010; config.md "Runtime overrides").

Covered: overrides and their audit action written in one transaction, which keys changed, JSON
null kept apart from SQL NULL, resets, the workload count queries, and revision 0010 upgrading a
populated 0009 store and downgrading cleanly.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect, text

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.repo import Store

NOW = "2026-12-20T10:00:00Z"


def make(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=lambda: NOW)


def test_overrides_and_their_audit_action_are_written_together(tmp_path: Path) -> None:
    store = make(tmp_path)
    after, changed = store.save_settings_overrides(
        set_values={"remediation.mode": "none", "remediation.provider.seed": None},
        reset=[],
        actor="token",
        request_id="req-1",
    )
    assert changed == ["remediation.mode", "remediation.provider.seed"]
    assert after == store.settings_overrides()
    assert after["remediation.provider.seed"] == {"value": None, "updated_at": NOW, "updated_by": "token"}
    assert after["remediation.mode"]["value"] == "none"
    [action] = store.list_audit()
    assert (action["action"], action["actor"], action["target"], action["request_id"]) == (
        "settings.update",
        "token",
        "settings",
        "req-1",
    )
    assert action["detail"] == {
        "set": {"remediation.mode": "none", "remediation.provider.seed": None},
        "reset": [],
        "previous": {"remediation.mode": None, "remediation.provider.seed": None},
    }


def test_unchanged_values_and_absent_resets_are_no_change_but_still_audited(tmp_path: Path) -> None:
    store = make(tmp_path)
    store.save_settings_overrides(
        set_values={"remediation.mode": "none"}, reset=[], actor="token", request_id=None
    )
    after, changed = store.save_settings_overrides(
        set_values={"remediation.mode": "none"}, reset=["incidents.explain"], actor="token", request_id=None
    )
    assert changed == []
    assert list(after) == ["remediation.mode"]
    assert len(store.list_audit()) == 2


def test_reset_deletes_and_records_the_previous_value(tmp_path: Path) -> None:
    store = make(tmp_path)
    store.save_settings_overrides(
        set_values={"remediation.limits.perFinding": 2}, reset=[], actor="token", request_id=None
    )
    after, changed = store.save_settings_overrides(
        set_values={"remediation.limits.perFinding": 3, "incidents.explain": "auto"},
        reset=[],
        actor="token",
        request_id=None,
    )
    assert changed == ["incidents.explain", "remediation.limits.perFinding"]
    assert store.list_audit()[0]["detail"]["previous"] == {
        "remediation.limits.perFinding": 2,
        "incidents.explain": None,
    }
    after, changed = store.save_settings_overrides(
        set_values={}, reset=["remediation.limits.perFinding"], actor="token", request_id=None
    )
    assert changed == ["remediation.limits.perFinding"]
    assert list(after) == ["incidents.explain"]
    assert store.list_audit()[0]["detail"]["previous"] == {"remediation.limits.perFinding": 3}


def test_v0010_adds_settings_overrides_to_a_populated_v0009_store_and_downgrades_cleanly(
    tmp_path: Path,
) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0009")
    store = Store(engine, clock=lambda: NOW)
    store.add_audit(actor="token", action="assessment.create")
    assert "settings_overrides" not in inspect(engine).get_table_names()

    upgrade(engine, "0010")
    assert current_revision(engine) == "0010"
    store.save_settings_overrides(
        set_values={"remediation.mode": "none"}, reset=[], actor="token", request_id=None
    )
    assert store.settings_overrides()["remediation.mode"]["value"] == "none"
    with engine.connect() as connection:  # the JSON column holds the wrapped value
        raw = connection.execute(text("SELECT value FROM settings_overrides")).scalar_one()
    assert "none" in str(raw)
    assert '"v"' in str(raw)

    downgrade(engine, "0009")
    assert current_revision(engine) == "0009"
    assert "settings_overrides" not in inspect(engine).get_table_names()
    assert len(store.list_audit()) == 2  # audit rows survive
    upgrade(engine)
    assert store.settings_overrides() == {}  # recreated empty


def test_open_counts_by_object_and_entity_cover_only_the_asked_keys(tmp_path: Path) -> None:
    store = make(tmp_path)
    finding = {
        "id": "f_0000000000000001",
        "kb_id": "k",
        "phase": "pre-change",
        "category": None,
        "severity": "high",
        "confidence": None,
        "object": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"},
        "field": None,
        "evidence": {},
        "message": "m",
        "remediation_hint": None,
        "sources": [],
        "snapshot_id": None,
        "current_version": None,
        "target_version": None,
        "kb_version": None,
        "created_at": NOW,
    }
    store.record_run("ua-1", [finding])
    assert store.open_finding_counts_by_object(["apps/Deployment/shop/web", "apps/Deployment/shop/api"]) == {
        "apps/Deployment/shop/web": 1
    }
    assert store.open_finding_counts_by_object([]) == {}
    assert store.open_incident_counts_by_entity(["apps/Deployment/shop/web"]) == {}
