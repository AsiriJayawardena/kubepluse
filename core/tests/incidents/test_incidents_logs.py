"""The last log patterns before a restart (data-formats §9, `last_logs`; ADR-0014)."""

from __future__ import annotations

from typing import Any

import pytest

from incidentfixtures import at, image_change, node, node_state, pod, pods, ts
from kubepulse.incidents import Incident, IncidentEngine, Inputs, WorkloadState
from kubepulse.incidents.logs import MAX_LOGS, last_logs_from_report, merge_last_logs
from kubepulse.incidents.model import LastLog
from kubepulse.incidents.pack import build_incident_pack
from kubepulse.redaction import Redactor

KEY = "/Pod/s14/s14-web-5d4f8c7b96-a1aaa"


def restart(
    name: str = KEY, *, t: float = 30, text: str = "password missing", **extra: Any
) -> dict[str, Any]:
    _, _, namespace, pod_name = name.split("/")
    lines = [{"level": "error", "text": text}]
    return {"namespace": namespace, "pod": pod_name, "container": "web", "at": ts(t), "lines": lines, **extra}


def report(*restarts: object, name: str = "worker-1") -> dict[str, Any]:
    return {"metadata": {"name": name}, "status": {"logTemplates": {"beforeRestart": list(restarts)}}}


def logs(*restarts: object, name: str = "worker-1") -> list[LastLog]:
    return last_logs_from_report(report(*restarts, name=name))


# ---------------------------------------------------------------- reading a report


def test_a_report_gives_the_pod_key_and_the_lines_in_order() -> None:
    lines = [{"level": "unknown", "text": "connecting"}, {"level": "error", "text": "password missing"}]
    (entry,) = logs(restart(lines=lines))
    assert entry.node == "worker-1"
    assert entry.to_dict() == {"pod": KEY, "container": "web", "at": ts(30), "lines": lines}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "text",
        {},
        restart(pod=""),
        restart(namespace=7),
        restart(container=None),
        restart(at="yesterday"),
        restart(lines=[]),
        restart(lines="password"),
        restart(lines=[{"level": "error"}, 3]),
        restart(text=" \x1b\n "),
    ],
)
def test_malformed_entries_are_left_out(raw: object) -> None:
    good = restart()
    assert [e.pod for e in logs(raw, good)] == [KEY]


def test_reports_without_the_list_give_nothing() -> None:
    for status in ({}, {"logTemplates": None}, {"logTemplates": {"beforeRestart": None}}, None):
        assert last_logs_from_report({"metadata": {"name": "n"}, "status": status}) == []


def test_text_is_bounded_and_cleaned() -> None:
    lines = [{"level": "loud", "text": "\x1b[31mred\x1b[0m\talert " + "x" * 400}] * 5
    (entry,) = logs(restart(lines=lines))
    assert len(entry.lines) == 3
    assert entry.lines[0].level == "unknown"
    assert entry.lines[0].text.startswith("[31mred [0m alert x")
    assert len(entry.lines[0].text) == 256


# ---------------------------------------------------------------- what an incident keeps


def test_only_its_own_pods_and_only_recent_restarts() -> None:
    other = "/Pod/shop/other-1"
    found = logs(restart(t=30), restart(other, t=40), restart(t=-700, text="long ago"))
    kept = merge_last_logs((), found, pods={KEY}, since=at(-600))
    assert [(e.pod, e.at) for e in kept] == [(KEY, ts(30))]


def test_the_same_words_are_one_entry_and_new_words_come_first() -> None:
    first = merge_last_logs((), logs(restart(t=30)), pods={KEY}, since=at(0))
    assert merge_last_logs(first, logs(restart(t=90)), pods={KEY}, since=at(0)) == first
    later = merge_last_logs(first, logs(restart(t=90, text="disk full")), pods={KEY}, since=at(0))
    assert [e.lines[0].text for e in later] == ["disk full", "password missing"]


def test_at_most_five_and_the_same_ones_every_time() -> None:
    found = logs(*(restart(t=i, text=f"reason {'x' * i}") for i in range(1, 10)))
    kept = merge_last_logs((), found, pods={KEY}, since=at(0))
    assert len(kept) == MAX_LOGS
    assert kept[0].at == ts(9)
    assert merge_last_logs(kept, found, pods={KEY}, since=at(0)) == kept


# ---------------------------------------------------------------- the engine


def crashing(t: float) -> dict[str, Any]:
    return pod(
        KEY.rsplit("/", 1)[1],
        template_hash="5d4f8c7b96",
        ready=False,
        waiting=("CrashLoopBackOff", "back-off 40s restarting failed container=web"),
        last=("Error", 1, ts(t - 5)),
        restarts=3,
    )


def evaluate(engine: IncidentEngine, t: int, *reports: list[LastLog]) -> list[Any]:
    change, _ = image_change("v3", at_s=0)
    inputs = Inputs(
        pods=pods(crashing(t)),
        nodes=[node_state(node("worker-1"))],
        workloads={"apps/Deployment/s14/s14-web": WorkloadState("apps/Deployment/s14/s14-web", 3, 2)},
        changes=[change],
        last_logs=[entry for found in reports for entry in found],
    )
    return list(engine.evaluate(at(t), inputs).updates)


def test_an_incident_carries_the_last_log_of_its_pod() -> None:
    engine = IncidentEngine()
    updates = [u for t in range(15, 200, 15) for u in evaluate(engine, t, logs(restart(t=10)))]
    assert [u.kind for u in updates] == ["opened"]  # the same words again and again are no update
    incident = updates[0].incident
    assert [e["lines"][0]["text"] for e in incident.to_dict()["last_logs"]] == ["password missing"]
    assert "password" not in incident.likely_cause  # no rule reads the log


def test_new_words_update_the_incident_and_survive_a_restart_of_core() -> None:
    engine = IncidentEngine()
    for t in range(15, 200, 15):
        evaluate(engine, t, logs(restart(t=10)))
    (update,) = evaluate(engine, 210, logs(restart(t=205, text="disk full")))
    assert (update.kind, update.fields) == ("updated", ("last_logs",))
    stored = update.incident.to_dict()
    assert Incident.from_dict(stored).to_dict() == stored
    again = IncidentEngine()
    again.restore([stored])
    assert evaluate(again, 225) == []
    (held,) = again.incidents()
    assert [e.lines[0].text for e in held.last_logs] == ["disk full", "password missing"]


def test_a_report_speaks_only_for_the_pods_of_its_own_node() -> None:
    engine = IncidentEngine()
    updates = [
        u for t in range(15, 200, 15) for u in evaluate(engine, t, logs(restart(t=10), name="worker-2"))
    ]
    assert updates[0].incident.last_logs == ()


def test_an_incident_stored_before_the_field_reads_as_empty() -> None:
    engine = IncidentEngine()
    (opened,) = [u for t in range(15, 200, 15) for u in evaluate(engine, t)]
    old = opened.incident.to_dict()
    del old["last_logs"]
    assert Incident.from_dict(old).last_logs == ()


def test_no_log_text_reaches_the_evidence_for_a_model_unless_asked_for() -> None:
    engine = IncidentEngine()
    updates = [u for t in range(15, 200, 15) for u in evaluate(engine, t, logs(restart(t=10)))]
    incident = updates[0].incident
    assert incident.last_logs
    pack = build_incident_pack(
        incident, redactor=Redactor(), max_context_tokens=6000, pods=pods(crashing(150)), objects={}
    )
    assert "password missing" not in "".join(item.text for item in pack.sent)
