"""The four actions for an incident (data-formats §11), one function each.

A function yields what it could change: a `Draft` with the exact change, or one with the reason why it is
not offered. An action that does not concern the incident yields nothing. The rules look at the incident
type, its linked changes and the objects, never at the name of a scenario or an app.

Whether a change works is not decided here: `plan` puts every draft through the `effect` check.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cached_property
from typing import Any, Final

from kubepulse.fixer.fields import read
from kubepulse.fixer.model import PREVIOUS_REVISION
from kubepulse.fixer.privacy import RESTARTED_AT, cut
from kubepulse.fixer.revision import runs, template_of
from kubepulse.fixes.drafts import (
    Draft,
    Obj,
    Operations,
    group_kind,
    key_label,
    label,
    memory_limits,
    setting,
    target_of,
)
from kubepulse.fixes.model import RAISE_MEMORY_LIMIT, RESTART_WORKLOAD, ROLLBACK_CHANGE, Tried
from kubepulse.graph.graph import ContextGraph
from kubepulse.incidents.links import (
    ChangeView,
    dns_component,
    matches_kind,
    network_infrastructure,
    restart_only,
    trigger_cutoff,
    views,
)
from kubepulse.incidents.model import Incident, format_time, key_kind, parse_time
from kubepulse.incidents.rollback import compute_rollback
from kubepulse.incidents.rules import RULES
from kubepulse.remediation.effect import limits_hit, quantity
from kubepulse.remediation.gitops.jsonpatch import json_equal, parse_pointer
from kubepulse.remediation.patched import containers, pod_spec
from kubepulse.snapshot.formats import REDACTED
from kubepulse.snapshot.model import Snapshot

ROLLED_KINDS: Final = frozenset({("apps", "Deployment"), ("apps", "StatefulSet"), ("apps", "DaemonSet")})
# The fixer's field manager (`fixer.owners`, which this package may not import).
FIXER_MANAGER: Final = "kubepulse-fixer"
MEMORY_FACTORS: Final = (2, 4, 8)
MAX_SUMMARY: Final = 160
# In these incidents the app itself fails, so anything in its pod template can be the reason.
APP_TYPES: Final = frozenset({"crash_loop", "oom", "config_error", "probe_failure", "unknown"})
REVISION: Final = "deployment.kubernetes.io/revision"  # set by the Deployment controller
# The controller's list of the earlier numbers of a ReplicaSet that it took into use again.
REVISION_HISTORY: Final = f"{REVISION}-history"


@dataclass(frozen=True)
class IncidentCase:
    """One incident, its linked changes and the cluster as it is now. `now` is the time to write into a
    restart, so that the same inputs give the same plan."""

    incident: Incident
    changes: tuple[ChangeView, ...]
    snapshot: Snapshot
    now: datetime
    tried: tuple[Tried, ...] = ()  # changes that were made for it and did not work

    @cached_property
    def workload(self) -> Obj | None:
        """The failing workload; None for an incident about a node or the whole cluster."""
        if self.incident.entity_kind != "workload":
            return None
        return self.snapshot.get(self.incident.entity_key)

    @cached_property
    def cause(self) -> ChangeView | None:
        return next((c for c in self.changes if c.id == self.incident.cause.change_id), None)

    @cached_property
    def suspects(self) -> tuple[ChangeView, ...]:
        """The linked changes that can explain the incident: the likely cause, then the newest first."""
        found = [c for c in self.changes if c is self.cause or self._explains(c)]
        return tuple(sorted(found, key=lambda c: (c is not self.cause, -c.ts.timestamp(), c.id)))

    def _explains(self, change: ChangeView) -> bool:
        """Whether an incident of this type can come from this change, judged as §9 judges the likely
        cause. For an app that fails by itself, anything in its pod template counts as well."""
        if change.op != "update" or change.actor == "controller" or restart_only(change):
            return False
        if change.ts > self._cutoff or change.ts < self._made(change.object):
            return False
        incident = self.incident
        kind = next((r.change for r in RULES if r.id == incident.cause.rule), None)
        if kind == "network":
            return change.category == "network" or dns_component(change) or network_infrastructure(change)
        if incident.entity_kind != "workload" or (kind is None and incident.type != "unknown"):
            return False
        # A ConfigMap is linked to a workload only when its pods use it.
        configmap = key_kind(change.object) == ("", "ConfigMap")
        used = (change.object,) if configmap else ()
        if matches_kind(kind, change, entity_key=incident.entity_key, configmaps=used):
            return True
        own = change.object == incident.entity_key and any(
            f.startswith("spec.template") for f in change.fields
        )
        return incident.type in APP_TYPES and (configmap or own)

    def _made(self, key: str) -> datetime:
        """When the object was created. An older record is about an earlier object of the same name."""
        metadata = (self.snapshot.get(key) or {}).get("metadata") or {}
        return parse_time(metadata.get("creationTimestamp")) or datetime.min.replace(tzinfo=UTC)

    @cached_property
    def _cutoff(self) -> datetime:
        """The latest time a cause can have: what came after the first signal did not cause it."""
        incident = self.incident
        if reopened := parse_time(incident.reopened_at):
            return reopened
        starts = [t for t in (parse_time(trigger.ts) for trigger in incident.triggers) if t is not None]
        return trigger_cutoff(parse_time(incident.opened_at) or self.now, starts)

    @cached_property
    def smallest_node(self) -> tuple[str, str] | None:
        """The node with the least memory among those the workload can run on, and how much that is."""
        graph = ContextGraph(self.snapshot)
        workload = next((w for w in graph.workloads if w.ref.key == self.incident.entity_key), None)
        offers = []
        for name in graph.schedulable_on(workload) if workload is not None else ():
            status = (self.snapshot.get(f"/Node//{name}") or {}).get("status") or {}
            memory = (status.get("allocatable") or {}).get("memory")
            if quantity(memory) is not None:
                offers.append((_amount(memory), name, str(memory)))
        return min(offers)[1:] if offers else None

    @cached_property
    def replica_sets(self) -> tuple[Obj, ...]:
        """The ReplicaSets of the failing Deployment, the newest revision first."""
        workload = self.workload
        if workload is None or group_kind(workload) != ("apps", "Deployment"):
            return ()
        uid = workload["metadata"].get("uid")
        owned = [
            rs
            for rs in self.snapshot.objects_of("ReplicaSet", "apps")
            if revision_number(rs)
            and any(
                o.get("uid") == uid and o.get("controller")
                for o in rs["metadata"].get("ownerReferences") or ()
            )
        ]
        return tuple(sorted(owned, key=revision_number, reverse=True))


def incident_case(
    incident: Incident | Mapping[str, Any],
    changes: Iterable[Any],
    snapshot: Snapshot,
    now: datetime | None = None,
    tried: Sequence[Tried] = (),
) -> IncidentCase:
    """The incident (§9) with those of the change records (§8) that are linked to it. Without `now`, the
    time the snapshot was taken counts."""
    incident = incident if isinstance(incident, Incident) else Incident.from_dict(incident)
    linked = {*incident.linked_changes, incident.cause.change_id}
    return IncidentCase(
        incident,
        tuple(c for c in views(changes) if c.id in linked),
        snapshot,
        now or parse_time(snapshot.meta.collected_at) or datetime.fromtimestamp(0, UTC),
        tuple(tried),
    )


def revision_number(obj: Obj) -> int:
    """The number the Deployment controller gives each version; 0 without one."""
    text = str(((obj.get("metadata") or {}).get("annotations") or {}).get(REVISION) or "")
    return int(text) if text.isdigit() else 0


def rollback_change(case: IncidentCase) -> Iterator[Draft]:
    """Put back what a linked change replaced."""
    for change in case.suspects:
        obj = case.snapshot.get(change.object)
        what = cut("; ".join(change.summary), MAX_SUMMARY)
        title = f"Undo the change to {key_label(change.object)}" + (f" ({what})" if what else "")
        reason, operations, would_write = _not_undoable(case, change), None, None
        if reason is None and obj is None:
            reason = "the object is no longer in the cluster"
        if reason is None:
            rollback = compute_rollback(change.document, current=obj)
            reason = rollback.reason
            if rollback.patch is not None:
                operations = _with_absence_tests(rollback.patch["body"])
            elif (unbound := compute_rollback(change.document).patch) is not None:
                would_write = tuple(unbound["body"])
        yield Draft(
            ROLLBACK_CHANGE,
            title,
            obj or {},
            operations,
            undo="Makes the undone change again",
            reason=reason,
            would_write=would_write,
        )


def _not_undoable(case: IncidentCase, change: ChangeView) -> str | None:
    if change.manager == FIXER_MANAGER:
        # Undoing an undo would bring back a change that was found not to work.
        return (
            "KubePulse made this change itself, as an approved fix or as the undo of one, "
            "and the record does not say which"
        )
    if change.actor == "controller":
        return f"{change.manager or 'a controller'} made this change by itself and would make it again"
    maintenance = case.incident.maintenance
    if maintenance is not None and change.id == maintenance.change_id:
        return f"it belongs to the planned maintenance of the node {maintenance.node}"
    return None


def _with_absence_tests(body: Sequence[Mapping[str, Any]]) -> Operations:
    """A computed rollback tests the values it replaces. A field it brings back must still be absent."""
    out: list[dict[str, Any]] = []
    for op in body:
        if op["op"] == "add" and not (out and out[-1]["op"] == "test" and out[-1]["path"] == op["path"]):
            out.append({"op": "test", "path": op["path"]})
        out.append(dict(op))
    return tuple(out)


def previous_revision(case: IncidentCase, offered: Sequence[Obj] = ()) -> Iterator[Draft]:
    """Go back to the last version of a Deployment that had a ready pod. `offered` are the Deployment's
    states after the changes that are already on the list: the same template is not offered twice."""
    deployment, sets = case.workload, case.replica_sets
    if deployment is None or not sets or not _never_ready(deployment, sets[0]):
        return
    newest = sets[0]
    earlier = next((rs for rs in sets[1:] if _had_ready_pod(deployment, newest, rs, sets)), None)
    if earlier is None:
        yield Draft(
            PREVIOUS_REVISION,
            f"Go back to an earlier version of {label(deployment)}",
            deployment,
            reason="no earlier version is known to have had a ready pod"
            if sets[1:]
            else "it has no earlier version",
        )
        return
    if any(same_template(state, earlier) for state in offered):
        return
    reason = None
    if (deployment.get("spec") or {}).get("revisionHistoryLimit") == 0:
        reason = "the Deployment keeps no old versions, so the change could not be undone"
    elif not runs(deployment, newest):
        reason = "the Deployment has changed again, and its new version has not started yet"
    elif _restarted(newest, earlier) and same_template(newest, earlier) and not _hidden_change(case):
        reason = "the earlier version differs only in the time of its restart"
    yield Draft(
        PREVIOUS_REVISION,
        f"Go back to revision {revision_number(earlier)} of {label(deployment)}",
        deployment,
        sets=(earlier, newest),
        undo=f"Goes back to revision {revision_number(newest)}, the version that runs now",
        unknown=_was_ready(earlier) + ", but only applying it shows whether the app recovers",
        reason=reason,
    )


def _ready(replica_set: Obj) -> int:
    return int((replica_set.get("status") or {}).get("readyReplicas") or 0)


def _condition(obj: Obj, kind: str) -> Mapping[str, Any]:
    conditions = (obj.get("status") or {}).get("conditions") or ()
    return next((c for c in conditions if c.get("type") == kind), {})


def _never_ready(deployment: Obj, newest: Obj) -> bool:
    """The Deployment controller says `NewReplicaSetAvailable` once a version has been rolled out."""
    return (
        not _ready(newest) and _condition(deployment, "Progressing").get("reason") != "NewReplicaSetAvailable"
    )


def _had_ready_pod(deployment: Obj, newest: Obj, earlier: Obj, sets: Sequence[Obj]) -> bool:
    """It has one now. Or it is the version before the newest one, and the Deployment was available until
    that one came: with the strategy `Recreate` the old pods stop first. When the newest ReplicaSet was in
    use before, its creation time does not say when this version came, so that cannot be told."""
    if _ready(earlier):
        return True
    if (newest["metadata"].get("annotations") or {}).get(REVISION_HISTORY):
        return False
    available = _condition(deployment, "Available")
    lost = parse_time(available.get("lastTransitionTime"))
    came = parse_time(newest["metadata"].get("creationTimestamp"))
    if earlier is not sets[1] or available.get("status") != "False" or lost is None or came is None:
        return False
    grace = pod_spec(deployment).get("terminationGracePeriodSeconds")
    return lost >= came - timedelta(seconds=60 + (grace if isinstance(grace, int) else 30))


def _was_ready(replica_set: Obj) -> str:
    if ready := _ready(replica_set):
        return f"{ready} of its pods {'is' if ready == 1 else 'are'} ready now"
    return "its pods were ready before the new version came"


def same_template(a: Obj, b: Obj) -> bool:
    """Whether two versions have the same pod template, as far as KubePulse can see, restarts aside."""

    def template(obj: Obj) -> Any:
        out = template_of(obj)
        metadata = out.get("metadata") or {}
        (metadata.get("annotations") or {}).pop(RESTARTED_AT, None)
        return {**out, "metadata": {k: v for k, v in metadata.items() if v}}

    return json_equal(template(a), template(b))


def _restarted(a: Obj, b: Obj) -> bool:
    tokens = ["spec", "template", "metadata", "annotations", RESTARTED_AT]
    return bool(read(a, tokens) != read(b, tokens))


def _hidden_change(case: IncidentCase) -> bool:
    """Whether a linked change replaced a value in the pod template that KubePulse does not keep."""
    entity = case.incident.entity_key
    for change in case.changes:
        ops = (change.document.get("diff") or {}).get("ops") or () if change.object == entity else ()
        for op in ops:
            path = str(op.get("path") or "")
            if path.startswith("/spec/template/spec/") and (op.get("value_changed") or REDACTED in str(op)):
                return True
    return False


def restart_workload(case: IncidentCase) -> Iterator[Draft]:
    """New pods with the same content, as `kubectl rollout restart` makes them."""
    workload = case.workload
    if case.incident.type not in ("crash_loop", "probe_failure") or workload is None:
        return
    if group_kind(workload) not in ROLLED_KINDS:
        return
    tokens = ["spec", "template", "metadata", "annotations", RESTARTED_AT]
    restarted = read(workload, tokens) is not None
    yield Draft(
        RESTART_WORKLOAD,
        f"Restart {label(workload)}",
        workload,
        setting(workload, tokens, format_time(case.now)),
        undo=("Puts the old restart time back" if restarted else "Removes the restart mark")
        + ", which restarts the pods once more",
        unknown="a restart changes nothing in the configuration, so it helps only when the app got stuck",
        reason=None
        if case.incident.cause.change_id is None
        else "a linked change explains the incident, and a restart does not undo it",
    )


def raise_memory_limit(case: IncidentCase) -> Iterator[Draft]:
    """More memory for a container that was killed at its limit."""
    workload = case.workload
    if case.incident.type != "oom" or workload is None or not pod_spec(workload):
        return
    if group_kind(workload) not in ROLLED_KINDS | {("batch", "CronJob")}:
        return
    hits = limits_hit(case.incident.entity_key, workload, case.snapshot.by_key)
    listed = {name: (pointer, container) for name, pointer, container in containers(workload)}
    floors = _tried_limits(case, workload)
    named_by_trigger: set[str] = set()
    named: set[str] = set()
    if not hits:
        # The killed pods can be gone while the incident is open, for example just after an undo.
        named_by_trigger = named = _killed_containers(case.incident) & set(listed)
        if not named and not floors:
            if len(listed) != 1:
                names = ", ".join(listed)
                yield _no_start(workload, f"which of the containers {names} was killed cannot be told")
                return
            named = set(listed)
    cause = case.cause
    # A change to something that ran before can raise the need for memory; its creation cannot.
    symptom = cause is not None and cause.op != "create" and not any("resources" in f for f in cause.fields)
    starts: dict[str, tuple[Any, str]] = {}  # the limit to multiply, and what the title says of it
    for name, (_, container) in listed.items():
        if name not in hits and name not in named and name not in floors:
            continue
        limit = ((container.get("resources") or {}).get("limits") or {}).get("memory")
        start, note = hits.get(name), "a pod was killed at {}"
        if start is None and name in named:
            start = limit  # no pod is left to say at which limit it was killed
        if (floor := floors.get(name)) is not None and (start is None or _amount(floor) > _amount(start)):
            start, note = floor, "{} was tried and did not help"
        if start is None:
            if name in named_by_trigger:
                why = f"the container {name} has no memory limit, so there is nothing to start from"
                yield _no_start(workload, why)
            continue
        differs = limit is None or _amount(start) != _amount(limit)
        starts[name] = start, f" ({note.format(start)})" if differs else ""
    for factor in (1, *MEMORY_FACTORS):
        for name, (pointer, container) in listed.items():
            if name not in starts or (factor == 1 and name not in floors):
                continue  # the tried limit itself is drafted so that `dropped` says why it is missing
            start, note = starts[name]
            wanted = floors[name] if factor == 1 else _times(start, factor)
            limit = ((container.get("resources") or {}).get("limits") or {}).get("memory")
            if limit is not None and _amount(wanted) <= _amount(limit):
                continue  # the limit has been raised that far already
            where = f"the container {name} in {label(workload)}"
            title = _memory_title(where, limit, wanted, "" if factor == 1 else note)
            yield Draft(
                RAISE_MEMORY_LIMIT,
                title + (" (this treats the symptom, not the change that caused it)" if symptom else ""),
                workload,
                _memory_operations(workload, parse_pointer(pointer), limit, wanted),
                undo=f"Sets the memory limit back to {limit}" if limit else "Removes the memory limit",
                reason=_too_big(case, wanted),
            )


def _memory_title(where: str, limit: Any, wanted: str, note: str) -> str:
    """Names the limit that is there now. `note` says where the new one comes from, if not from that."""
    if limit is None:
        return f"Set a memory limit of {wanted} for {where}{note}"
    return f"Raise the memory limit of {where} from {limit} to {wanted}{note}"


def _killed_containers(incident: Incident) -> set[str]:
    """The containers that the incident's triggers (§9, `<pod>#<container>:<Reason>`) name as killed."""
    found = set()
    for trigger in incident.triggers:
        container, _, reason = trigger.ref.rpartition("#")[2].rpartition(":")
        if reason == "OOMKilled":
            found.add(container)
    return found


def _tried_limits(case: IncidentCase, workload: Obj) -> dict[str, str]:
    """By container, the highest memory limit that was tried and did not help: it counts as one that was
    hit. A limit for which no node had room was never reached, so it does not."""
    names = {pointer: name for name, pointer, _ in containers(workload)}
    out: dict[str, str] = {}
    for tried in case.tried:
        if tried.action != RAISE_MEMORY_LIMIT or tried.no_room or tried.target != target_of(workload):
            continue
        for pointer, limit in memory_limits(tried.operations or ()).items():
            name = names.get(pointer)
            if name is not None and _amount(limit) > _amount(out.get(name)):
                out[name] = limit
    return out


def _no_start(workload: Obj, why: str) -> Draft:
    title = f"Raise the memory limit in {label(workload)}"
    return Draft(RAISE_MEMORY_LIMIT, title, workload, reason=f"no killed pod is left, and {why}")


def _times(value: Any, factor: int) -> str:
    """`64Mi` times 2 is `128Mi`: the unit stays."""
    text = str(value).strip()
    match = re.match(r"[0-9.]+", text)
    number = match.group() if match else "0"
    return f"{(Decimal(number) * factor).normalize():f}{text[len(number) :]}"


def _amount(value: Any) -> Decimal:
    return quantity(value) or Decimal(0)


def _memory_operations(workload: Obj, container: list[str], limit: Any, wanted: str) -> Operations:
    """The new limit. Without a request the old limit was used as one, so it is written down: a higher
    limit must not ask the scheduler for more."""
    resources = [*container, "resources"]
    change = setting(workload, [*resources, "limits", "memory"], wanted)
    if limit is None or read(workload, [*resources, "requests", "memory"]) is not None:
        return change
    return (*change, *setting(workload, [*resources, "requests", "memory"], limit))


def _too_big(case: IncidentCase, wanted: str) -> str | None:
    if case.smallest_node is None:
        return None
    name, memory = case.smallest_node
    if _amount(wanted) <= _amount(memory):
        return None
    return f"the node {name}, where the pods can run, offers only {memory}"
