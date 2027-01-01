"""Store revision for incidents (data-formats §9; api.md "Incidents").

Migration up and down on a populated store; the §9 document round trip (triggers and links in their
own tables); re-saves that write only the differences; the cheap `last_signal_at` update; the
restore read; listing with filters and the cursor; the overview counts; the timeline's incident
items; retention; agent problems as runtime findings; and `get_changes`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect

from kubepulse.incidents import Incident
from kubepulse.store.db import current_revision, downgrade, head_revision, sqlite_engine, upgrade
from kubepulse.store.repo import FindingFilter, IncidentFilter, Store

PREVIOUS, REVISION = "0005", "0006"  # the revision before incidents, and the incidents revision
START = datetime(2026, 12, 17, 10, 0, 0, tzinfo=UTC)
NEW_TABLES = {"incidents", "incident_triggers", "incident_links"}
WEB = "apps/Deployment/shop/web"


def at(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def incident(
    n: int,
    *,
    kind: str = "workload",
    key: str = WEB,
    state: str = "open",
    type_: str = "image_pull",
    severity: str = "medium",
    opened: float = 0,
    resolved: float | None = None,
    reopened: float | None = None,
    signal: float | None = None,
    triggers: list[dict[str, Any]] | None = None,
    changes: tuple[str, ...] = (),
    findings: tuple[str, ...] = (),
    analyses: tuple[str, ...] = (),
    maintenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": f"i_{n:016x}",
        "entity": {"kind": kind, "key": key},
        "state": state,
        "opened_at": at(opened),
        "resolved_at": at(resolved) if resolved is not None else None,
        "reopened_at": at(reopened) if reopened is not None else None,
        "last_signal_at": at(signal if signal is not None else opened),
        "type": type_,
        "severity": severity,
        "likely_cause": "The image or tag doesn't exist: registry.example/web:v2",
        "cause": {
            "rule": "image_pull.not_found",
            "change_id": changes[0] if changes else None,
            "confidence": 0.8,
        },
        "affected": {"pods": 1, "nodes": ["worker-1"], "pod_keys": ["/Pod/shop/web-abc"], "workloads": [key]},
        "during_rollout": None,
        "during_maintenance": maintenance is not None,
        "maintenance": maintenance,
        "last_logs": [],
        "triggers": triggers
        if triggers is not None
        else [{"kind": "reason", "ref": "/Pod/shop/web-abc#web:ImagePullBackOff", "ts": at(opened - 2)}],
        "linked_changes": list(changes),
        "linked_findings": list(findings),
        "analyses": list(analyses),
    }


def change(n: int, minute: float, obj: str = WEB) -> dict[str, Any]:
    return {
        "id": f"c_{n:016x}",
        "ts": at(minute),
        "object": obj,
        "op": "update",
        "generation": {"before": 1, "after": 2},
        "manager": "kubectl-set",
        "manager_operation": "Update",
        "actor": "user",
        "category": "workload",
        "summary": ["image web: registry.example/web:v1 → registry.example/web:v2"],
        "fields": ["spec.template.spec.containers[web].image"],
        "diff": {
            "format": "json-patch",
            "ops": [
                {
                    "op": "replace",
                    "path": "/spec/template/spec/containers/0/image",
                    "value": "registry.example/web:v2",
                    "before": "registry.example/web:v1",
                }
            ],
            "redacted": False,
        },
    }


def agent_finding(node: str) -> dict[str, Any]:
    from kubepulse.incidents import AgentProblem
    from kubepulse.service.incidents import agent_problem_finding

    return agent_problem_finding(AgentProblem(node=node, since=at(1)), at(2))


@pytest.fixture
def store(tmp_path: Path) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=lambda: at(0))


# ---------------------------------------------------------------- migration


def test_the_incidents_revision_upgrades_a_populated_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, PREVIOUS)
    assert not NEW_TABLES & set(inspect(engine).get_table_names())
    old = Store(engine, clock=lambda: at(0))
    old.add_changes([change(1, 0)])
    old.add_audit(actor="token", action="assessment.create")

    upgrade(engine, REVISION)
    assert current_revision(engine) == REVISION
    assert set(inspect(engine).get_table_names()) >= NEW_TABLES
    assert {i["name"] for i in inspect(engine).get_indexes("incidents")} == {
        "ix_incidents_opened",
        "ix_incidents_state",
        "ix_incidents_entity",
        "ix_incidents_resolved",
        "ix_incidents_reopened",
    }
    assert {i["name"] for i in inspect(engine).get_indexes("incident_triggers")} == {
        "ix_incident_triggers_incident"
    }
    assert {i["name"] for i in inspect(engine).get_indexes("incident_links")} == {"ix_incident_links_ref"}
    upgrade(engine)  # today's models write the columns later revisions add (0012: maintenance)
    store = Store(engine, clock=lambda: at(0))
    store.save_incidents([incident(1, changes=("c_0000000000000001",))])
    assert store.get_change("c_0000000000000001") is not None  # data from earlier revisions survives
    assert len(store.list_audit()) == 1

    downgrade(engine, PREVIOUS)
    assert current_revision(engine) == PREVIOUS
    assert not NEW_TABLES & set(inspect(engine).get_table_names())
    assert store.get_change("c_0000000000000001") is not None
    upgrade(engine)
    assert store.get_incident("i_0000000000000001") is None  # recreated empty
    upgrade(engine)  # idempotent


# ---------------------------------------------------------------- documents


def test_a_document_round_trips_with_its_triggers_and_links(store: Store) -> None:
    doc = incident(
        1,
        triggers=[
            {"kind": "reason", "ref": "/Pod/shop/web-abc#web:ErrImagePull", "ts": at(-2)},
            {"kind": "event", "ref": "uid-1", "ts": at(-1)},
            {"kind": "detection", "ref": "d_0000000000000001", "ts": at(-1)},
        ],
        changes=("c_0000000000000002", "c_0000000000000001"),
        findings=("f_00000000000000aa",),
        analyses=("a_0000000000000001",),
    )
    store.save_incidents([doc])
    stored = store.get_incident(doc["id"])
    assert stored == {
        **doc,
        "triggers": sorted(doc["triggers"], key=lambda t: (t["ts"], t["kind"], t["ref"])),
    }
    assert list(stored) == list(doc)  # keys in §9 order
    assert Incident.from_dict(stored).to_dict() == stored
    (summary,) = store.list_incidents(IncidentFilter(), limit=10).items
    assert "triggers" not in summary
    assert summary["trigger_count"] == 3
    assert summary["linked_changes"] == ["c_0000000000000002", "c_0000000000000001"]  # order kept


def test_a_re_save_writes_the_differences(store: Store) -> None:
    doc = incident(1, changes=("c_0000000000000001",))
    store.save_incidents([doc])
    later = incident(
        1,
        severity="critical",
        signal=5,
        triggers=[
            {"kind": "reason", "ref": "/Pod/shop/web-abc#web:ImagePullBackOff", "ts": at(-3)},  # ts moved
            {"kind": "reason", "ref": "/Pod/shop/web-def#web:ImagePullBackOff", "ts": at(1)},
        ],
        changes=("c_0000000000000003", "c_0000000000000001"),
        findings=("f_00000000000000aa",),
    )
    store.save_incidents([later])
    stored = store.get_incident(doc["id"])
    assert stored is not None
    assert stored["severity"] == "critical"
    assert stored["triggers"] == later["triggers"]
    assert stored["linked_changes"] == ["c_0000000000000003", "c_0000000000000001"]
    assert stored["linked_findings"] == ["f_00000000000000aa"]
    assert store.list_incidents(IncidentFilter(), limit=10).items[0]["trigger_count"] == 2
    store.save_incidents([incident(1, triggers=[])])
    assert store.get_incident(doc["id"])["triggers"] == []  # type: ignore[index]


# ---------------------------------------------------------------- planned maintenance (revision 0012)

MAINTENANCE = {
    "node": "worker-2",
    "change_id": "c_00000000000000c1",
    "manager": "kubectl-cordon",
    "since": at(-5),
    "until": None,
    "rollout_id": None,
}
# Written before `nodes` existed (review 2026-12-22 m1): it reads back as [node].
READ = {**MAINTENANCE, "nodes": ["worker-2"]}


def test_last_logs_round_trip_and_stay_out_of_the_list(store: Store) -> None:
    """Revision 0016. An incident stored without the field reads as an empty list."""
    lines = [{"level": "error", "text": "disk full"}]
    logs = [{"pod": "/Pod/shop/web-1", "container": "web", "at": at(1), "lines": lines}]
    store.save_incidents([incident(1), {**incident(2, opened=1), "last_logs": logs}])
    assert [store.get_incident(f"i_000000000000000{n}")["last_logs"] for n in (1, 2)] == [[], logs]  # type: ignore[index]
    assert all("last_logs" not in i for i in store.list_incidents(IncidentFilter(), limit=10).items)


def test_planned_maintenance_round_trips_and_filters(store: Store) -> None:
    store.save_incidents([incident(1), incident(2, opened=1, maintenance=MAINTENANCE)])
    stored = store.get_incident("i_0000000000000002")
    assert stored is not None
    assert (stored["during_maintenance"], stored["maintenance"]) == (True, READ)
    assert list(stored)[12:15] == ["during_rollout", "during_maintenance", "maintenance"]  # §9 order
    assert Incident.from_dict(stored).to_dict() == stored
    plain = store.get_incident("i_0000000000000001")
    assert plain is not None
    assert (plain["during_maintenance"], plain["maintenance"]) == (False, None)

    def ids(flt: IncidentFilter) -> list[str]:
        return [i["id"][-1] for i in store.list_incidents(flt, limit=10).items]

    assert ids(IncidentFilter(maintenance=True)) == ["2"]
    assert ids(IncidentFilter(maintenance=False)) == ["1"]
    assert ids(IncidentFilter()) == ["2", "1"]
    summary = store.list_incidents(IncidentFilter(maintenance=True), limit=10).items[0]
    assert summary["maintenance"] == READ
    several = {**MAINTENANCE, "nodes": ["worker-1", "worker-2"]}
    store.save_incidents([incident(3, opened=2, maintenance=several)])
    third = store.get_incident("i_0000000000000003")
    assert third is not None
    assert third["maintenance"] == several
    # The maintenance ended: a re-save writes `until`; the flag stays.
    store.save_incidents([incident(2, opened=1, maintenance={**MAINTENANCE, "until": at(3)})])
    again = store.get_incident("i_0000000000000002")
    assert again is not None
    assert again["maintenance"]["until"] == at(3)
    assert again["during_maintenance"] is True


def test_revision_0012_adds_planned_maintenance_to_a_populated_store_and_downgrades_cleanly(
    tmp_path: Path,
) -> None:
    from sqlalchemy import text

    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, "0011")
    columns = {c["name"] for c in inspect(engine).get_columns("incidents")}
    assert not {"during_maintenance", "maintenance"} & columns
    with engine.begin() as connection:  # an incident written by revision 0011 code
        connection.execute(
            text(
                "INSERT INTO incidents (id, entity_kind, entity_key, namespace, state, type, severity, "
                "opened_at, last_signal_at, likely_cause, cause, affected, trigger_count, created_at, "
                "updated_at) VALUES ('i_0000000000000001', 'workload', :key, 'shop', 'open', 'image_pull', "
                "'medium', :ts, :ts, 'x', :cause, :affected, 0, :ts, :ts)"
            ),
            {
                "key": WEB,
                "ts": at(0),
                "cause": '{"rule": "image_pull.not_found", "change_id": null, "confidence": 0.8}',
                "affected": '{"pods": 1, "nodes": [], "pod_keys": [], "workloads": []}',
            },
        )
    upgrade(engine)
    assert current_revision(engine) == head_revision()  # 0012 and later
    assert {"during_maintenance", "maintenance"} <= {
        c["name"] for c in inspect(engine).get_columns("incidents")
    }
    store = Store(engine, clock=lambda: at(0))
    old = store.get_incident("i_0000000000000001")
    assert old is not None
    assert (old["during_maintenance"], old["maintenance"]) == (False, None)
    assert [i["id"] for i in store.list_incidents(IncidentFilter(maintenance=False), limit=10).items] == [
        "i_0000000000000001"
    ]
    store.save_incidents([incident(2, opened=1, maintenance=MAINTENANCE)])

    downgrade(engine, "0011")
    assert current_revision(engine) == "0011"
    assert not {"during_maintenance", "maintenance"} & {
        c["name"] for c in inspect(engine).get_columns("incidents")
    }
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT id FROM incidents ORDER BY id")).scalars().all()
    assert rows == ["i_0000000000000001", "i_0000000000000002"]
    upgrade(engine)
    again = store.get_incident("i_0000000000000002")
    assert again is not None
    assert again["maintenance"] is None


def test_touch_sets_last_signal_at_only(store: Store) -> None:
    store.save_incidents([incident(1), incident(2, key="/Node//worker-2", kind="node"), incident(3)])
    store.touch_incidents(
        {"i_0000000000000001": at(5), "i_0000000000000002": at(5), "i_0000000000000003": at(4)}
    )
    assert store.get_incident("i_0000000000000001")["last_signal_at"] == at(5)  # type: ignore[index]
    assert store.get_incident("i_0000000000000003")["last_signal_at"] == at(4)  # type: ignore[index]
    assert store.get_incident("i_0000000000000002")["state"] == "open"  # type: ignore[index]
    store.touch_incidents({})


def test_restore_reads_open_incidents_and_those_resolved_within_the_window(store: Store) -> None:
    store.save_incidents(
        [
            incident(1, opened=0),
            incident(2, opened=1, state="resolved", resolved=30),
            incident(3, opened=2, state="resolved", resolved=10),
        ]
    )
    restored = store.incidents_for_restore(resolved_since=at(20))
    assert [d["id"] for d in restored] == ["i_0000000000000001", "i_0000000000000002"]
    assert all("triggers" in d for d in restored)


# ---------------------------------------------------------------- listing


def seed_list(store: Store) -> None:
    store.save_incidents(
        [
            incident(1, opened=0, severity="critical"),
            incident(2, opened=10, kind="node", key="/Node//worker-2", type_="node_down", severity="high"),
            incident(
                3, opened=20, kind="cluster", key="cluster", type_="network", state="resolved", resolved=40
            ),
            incident(4, opened=30, key="apps/Deployment/other/api", type_="crash_loop"),
            incident(5, opened=30, key="/Pod/shop/debug", type_="oom", severity="low"),
        ]
    )


def ids(items: list[dict[str, Any]]) -> list[int]:
    return [int(i["id"][2:], 16) for i in items]


def test_list_is_newest_first_with_a_cursor(store: Store) -> None:
    seed_list(store)
    page = store.list_incidents(IncidentFilter(), limit=2)
    assert ids(page.items) == [4, 5]  # same opened_at: by id
    page2 = store.list_incidents(IncidentFilter(), limit=2, cursor=page.next_cursor)
    assert ids(page2.items) == [3, 2]
    page3 = store.list_incidents(IncidentFilter(), limit=2, cursor=page2.next_cursor)
    assert ids(page3.items) == [1]
    assert page3.next_cursor is None


@pytest.mark.parametrize(
    ("flt", "expected"),
    [
        (IncidentFilter(states=("open",)), [4, 5, 2, 1]),
        (IncidentFilter(states=("resolved",)), [3]),
        (IncidentFilter(types=("node_down", "network")), [3, 2]),
        (IncidentFilter(severities=("critical", "low")), [5, 1]),
        (IncidentFilter(namespace="shop"), [5, 1]),
        (IncidentFilter(namespace=""), [3, 2]),
        (IncidentFilter(entity_kind="node"), [2]),
        (IncidentFilter(entity="cluster"), [3]),
        (IncidentFilter(entity=WEB, states=("open",)), [1]),
    ],
)
def test_list_filters(store: Store, flt: IncidentFilter, expected: list[int]) -> None:
    seed_list(store)
    assert ids(store.list_incidents(flt, limit=50).items) == expected


def test_the_open_incidents_in_short(store: Store) -> None:
    store.save_incidents([incident(1, severity="high"), incident(2, state="resolved", resolved=5)])
    [ref] = store.open_incident_refs()
    assert (ref["id"], ref["type"], ref["severity"]) == ("i_0000000000000001", "image_pull", "high")
    assert (ref["entity_kind"], ref["entity_key"]) == ("workload", WEB)


def test_counts_and_timeline_items(store: Store) -> None:
    seed_list(store)
    store.save_incidents(
        [incident(6, opened=50, reopened=55, severity="critical", key="apps/Deployment/x/y")]
    )
    assert store.incident_counts() == {"open": 5, "critical": 2}
    rows = store.timeline_incidents(from_ts=at(15), to_ts=at(60), after=None, limit=50)
    events = sorted((ts, event, doc["id"][-1]) for ts, event, doc in rows)
    assert events == [
        (at(20), "opened", "3"),
        (at(30), "opened", "4"),
        (at(30), "opened", "5"),
        (at(40), "resolved", "3"),
        (at(50), "opened", "6"),
        (at(55), "reopened", "6"),
    ]
    first = next(doc for _, _, doc in rows if doc["id"].endswith("3"))
    assert first == {
        "id": "i_0000000000000003",
        "entity": {"kind": "cluster", "key": "cluster"},
        "type": "network",
        "severity": "medium",
    }
    after = store.timeline_incidents(
        from_ts=at(15), to_ts=at(60), after=[at(40), "incident", "i_0000000000000003"], limit=50
    )
    assert sorted(ts for ts, _, _ in after) == [at(20), at(30), at(30)]


def test_retention_deletes_resolved_incidents_with_their_rows(store: Store) -> None:
    seed_list(store)
    store.save_incidents([incident(7, state="resolved", resolved=1, changes=("c_0000000000000001",))])
    removed = store.prune_incidents(30, now=START + timedelta(days=30, minutes=30))
    assert removed == 1  # resolved at minute 1; resolved at minute 40 is younger than the cutoff
    assert store.get_incident("i_0000000000000007") is None
    assert store.get_incident("i_0000000000000003") is not None
    assert store.get_incident("i_0000000000000001") is not None  # open: kept
    with store.engine.connect() as connection:
        from sqlalchemy import text

        left = connection.execute(
            text("SELECT COUNT(*) FROM incident_links WHERE incident_id = 'i_0000000000000007'")
        ).scalar()
        triggers = connection.execute(
            text("SELECT COUNT(*) FROM incident_triggers WHERE incident_id = 'i_0000000000000007'")
        ).scalar()
    assert left == 0
    assert triggers == 0


# ---------------------------------------------------------------- findings and changes


def test_agent_problems_are_runtime_findings_an_assessment_never_resolves(store: Store) -> None:
    outcome = store.sync_runtime_findings(
        "kubepulse-agent-silent", [agent_finding("w1"), agent_finding("w2")]
    )
    assert len(outcome.created) == 2
    store.record_run("ua-1", [])  # an assessment run with no findings
    flt = FindingFilter(kb_id="kubepulse-agent-silent")
    assert len(store.list_findings(flt, limit=10).items) == 2
    refs = store.open_finding_refs()
    assert {r["object_key"] for r in refs} == {"/Node//w1", "/Node//w2"}
    outcome = store.sync_runtime_findings("kubepulse-agent-silent", [agent_finding("w2")])
    assert [f["object"]["name"] for f in outcome.resolved] == ["w1"]
    assert outcome.created == []
    assert outcome.updated == 1
    outcome = store.sync_runtime_findings("kubepulse-agent-silent", [agent_finding("w1")])
    assert [f["object"]["name"] for f in outcome.reopened] == ["w1"]
    assert [f["object"]["name"] for f in outcome.resolved] == ["w2"]
    (open_one,) = store.list_findings(flt, limit=10).items
    assert open_one["assessment_id"] is None
    assert open_one["phase"] == "runtime"


def test_the_open_findings_of_some_kb_entries(store: Store) -> None:
    kb_id = "kubepulse-agent-silent"
    store.sync_runtime_findings(kb_id, [agent_finding("w1"), agent_finding("w2")])
    store.sync_runtime_findings(kb_id, [agent_finding("w2")])  # w1 is resolved
    [short] = store.open_finding_refs()
    [found] = store.open_findings_of([kb_id, "kb-unknown", kb_id])
    assert (short["kb_id"], short["object_key"]) == (kb_id, "/Node//w2")
    assert short["severity"] == agent_finding("w2")["severity"]
    assert found == {
        **short,
        "field": None,
        "target_version": None,
        "evidence": agent_finding("w2")["evidence"],
    }
    assert store.open_findings_of([]) == store.open_findings_of(["kb-unknown"]) == []


def test_get_changes_returns_the_stored_ones_by_id(store: Store) -> None:
    store.add_changes([change(1, 0), change(2, 1)])
    found = store.get_changes(["c_0000000000000002", "c_00000000000000ff", "c_0000000000000001"])
    assert set(found) == {"c_0000000000000001", "c_0000000000000002"}
    assert found["c_0000000000000002"]["ts"] == at(1)
    assert store.get_changes([]) == {}
