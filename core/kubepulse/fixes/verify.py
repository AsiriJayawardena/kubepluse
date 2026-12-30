"""The signals that show whether a change works (data-formats §11, "Verification"). Pure.

A `Scene` is what core sees of the objects that a change concerns, at one moment (`scene.py` collects it).

- `baseline` keeps what the first scene says, just before the change is sent. A later look needs it to
  tell a new pod from an old one, and "worse than before" from "bad already".
- `readings` compares a later scene with the baseline: one `Reading` for each signal of the action.
  Without a scene every signal is `missing`.

`verdict.py` turns the readings, and since when each has held, into a verdict.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from kubepulse.fixer.model import PREVIOUS_REVISION, format_time
from kubepulse.fixes.drafts import group_kind
from kubepulse.fixes.model import (
    ACCEPT_NEW_LABEL,
    ADD_TOLERATION,
    RAISE_MEMORY_LIMIT,
    RELAX_PDB,
    RESTART_WORKLOAD,
    ROLLBACK_CHANGE,
    SCALE_OUT,
)
from kubepulse.fixes.plan import COREDNS
from kubepulse.fixes.record import Record
from kubepulse.incidents.rules import WAITING_SIGNALS
from kubepulse.incidents.signals import PodState, pod_observations
from kubepulse.remediation.gitops.mapping import target_key
from kubepulse.service.workloads import replicas_of

Obj = Mapping[str, Any]
Result = Literal["met", "not_met", "missing"]

FOR_INCIDENTS: Final = frozenset({ROLLBACK_CHANGE, PREVIOUS_REVISION, RESTART_WORKLOAD, RAISE_MEMORY_LIMIT})

FEWER_PODS_S: Final = 60.0
NO_NODE_S: Final = 120.0
LOST_NODE_S: Final = 45.0  # one report is one round of probes, and one lost round proves nothing
GOOD_RATIO: Final = 0.9  # of the probes of a node
FALL: Final = 0.2
MAX_NAMES: Final = 3

STATUS: Final = "object status"
REPORTS: Final = "node reports"
ANALYZER: Final = "analyzer"
OUT_OF_DATE: Final = "KubePulse does not see the current state of the cluster at the moment."


# ---------------------------------------------------------------- what core sees


@dataclass(frozen=True)
class Report:
    """The probe ratios of a node's NodeReport. Only a fresh report counts."""

    cross_node: float | None = None
    dns: float | None = None


@dataclass(frozen=True)
class Subject:
    """What a fix is about besides the object it changes. It stays the same while the fix is watched."""

    about: Literal["finding", "workload", "node", "cluster"]
    workload: str | None = None  # the key of the workload whose pods are watched
    node: str | None = None  # the node the incident is about


@dataclass(frozen=True)
class Scene:
    at: datetime
    subject: Subject
    target: Obj | None = None
    workload: Obj | None = None
    pods: tuple[PodState, ...] = ()  # of the workload
    nodes: frozenset[str] = frozenset()
    ready_nodes: frozenset[str] = frozenset()
    reports: Mapping[str, Report] = field(default_factory=dict)  # the fresh ones, by node
    dns_pods: tuple[PodState, ...] = ()
    findings: tuple[str, ...] | None = None  # the ids that the analyzer reports now; None: it cannot tell
    selected: Mapping[str, Sequence[str]] | None = None  # the nodes that each selector of the object picks


@dataclass(frozen=True)
class Reading:
    """One signal. `why` is one sentence for the verdict when it is not met or missing."""

    name: str
    label: str
    source: str
    result: Result
    before: str | None = None
    target: str | None = None
    value: str | None = None
    why: str = ""
    breaks_after: float | None = None  # seconds; None: it never leads to an early undo


# ---------------------------------------------------------------- the workload


@dataclass(frozen=True)
class _Rollout:
    wanted: int
    ready: int
    available: int
    new: int  # pods of the current version
    complete: bool  # every pod is of the current version and available


def _rollout(obj: Obj) -> _Rollout | None:
    """How far the controller is with the version it knows; None for a kind without copies."""
    counts = replicas_of(obj)
    if counts is None:
        return None
    wanted, new = counts["desired"] or 0, counts["updated"] or 0
    available = counts["available"] or 0
    status, spec = obj.get("status") or {}, obj.get("spec") or {}
    needed = wanted
    if obj.get("kind") == "StatefulSet":  # the pods below the partition keep the old version
        rolling = (spec.get("updateStrategy") or {}).get("rollingUpdate") or {}
        needed = max(0, wanted - int(rolling.get("partition") or 0))
    # A Deployment counts the pods of the old version too, until they are gone.
    old_ones = obj.get("kind") == "Deployment" and int(status.get("replicas") or 0) > new
    complete = new >= needed and available >= wanted and not old_ones
    return _Rollout(wanted, counts["ready"] or 0, available, new, complete)


def _generations(obj: Obj) -> tuple[int, int]:
    """The version of the object, and the one its controller has seen."""
    made = (obj.get("metadata") or {}).get("generation")
    seen = (obj.get("status") or {}).get("observedGeneration")
    return int(made or 0), int(seen or 0)


def _may_be_missing(obj: Obj) -> int:
    """How many pods a rollout of this workload may take away at a time (its `maxUnavailable`)."""
    rollout, (_, kind) = _rollout(obj), group_kind(obj)
    if rollout is None:
        return 0
    spec = obj.get("spec") or {}
    if kind != "Deployment":
        rolling = (spec.get("updateStrategy") or {}).get("rollingUpdate") or {}
        return _share(rolling.get("maxUnavailable", 1), rollout.wanted, math.ceil)
    strategy = spec.get("strategy") or {}
    if strategy.get("type") == "Recreate":
        return rollout.wanted
    rolling = strategy.get("rollingUpdate") or {}
    missing = _share(rolling.get("maxUnavailable", "25%"), rollout.wanted, math.floor)
    extra = _share(rolling.get("maxSurge", "25%"), rollout.wanted, math.ceil)
    return missing if missing or extra else 1  # with 0 and 0 nothing could move, so Kubernetes takes 1


def _share(value: Any, of: int, whole: Callable[[float], int]) -> int:
    """A number, or a percentage of the wanted pods."""
    try:
        if isinstance(value, str) and value.endswith("%"):
            return whole(int(value[:-1]) * of / 100)
        return int(value)
    except (TypeError, ValueError):
        return 0


def remembered(base: Mapping[str, Any]) -> Subject:
    return Subject(base["about"], base["workload"], base["node"])


def _living(pods: Iterable[PodState]) -> list[PodState]:
    return [p for p in pods if not p.deleting and p.phase not in ("Succeeded", "Failed")]


def _failing(pod: PodState) -> str | None:
    """Why a pod does not start, or fails again and again. None for one that is only on its way."""
    for container in pod.containers:
        if container.waiting_reason in WAITING_SIGNALS:
            return container.waiting_reason
        if container.last_reason == "OOMKilled":
            return "OOMKilled"
    return None


# ---------------------------------------------------------------- before the change


def baseline(record: Record, chosen: Mapping[str, Any], scene: Scene) -> dict[str, Any]:
    """What has to be remembered from before the change. Plain values, for the store."""
    rollout = None if scene.workload is None else _rollout(scene.workload)
    status = (scene.target or {}).get("status") or {}
    allowed = status.get("disruptionsAllowed") if chosen["action"] == RELAX_PDB else None
    return {
        "at": format_time(scene.at),
        "about": scene.subject.about,
        "workload": scene.subject.workload,
        "copies": rollout is not None,
        "generation": 0 if scene.target is None else _generations(scene.target)[0],
        "wanted": 0 if rollout is None else rollout.wanted,
        "ready": 0 if rollout is None else rollout.ready,
        "available": 0 if rollout is None else rollout.available,
        "pods": sorted(p.uid for p in scene.pods if p.uid),
        "node": scene.subject.node,
        "nodes": sorted(scene.ready_nodes),
        "cross_node": {n: r.cross_node for n, r in sorted(scene.reports.items()) if r.cross_node is not None},
        "dns_pods": sorted(p.uid for p in _living(scene.dns_pods) if p.uid and p.ready),
        "findings": None if scene.findings is None else sorted(scene.findings),
        "selected": None if scene.selected is None else {k: sorted(v) for k, v in scene.selected.items()},
        "disruptions_allowed": allowed,
        "finding": record["trigger"]["id"] if record["trigger"]["type"] == "finding" else None,
    }


# ---------------------------------------------------------------- the signals


@dataclass(frozen=True)
class _Seen:
    result: Result
    value: str | None = None
    why: str = ""


@dataclass(frozen=True)
class _Row:
    """A signal of an action, and how to read it from a scene."""

    name: str
    label: str
    source: str
    read: Callable[[Scene], _Seen]
    before: str | None = None
    target: str | None = None
    breaks_after: float | None = None


def readings(
    chosen: Mapping[str, Any], base: Mapping[str, Any], scene: Scene | None, *, open_after: timedelta
) -> list[Reading]:
    """The signals of an approved change as they are now. `open_after` is how long a sign has to last
    before it counts for an incident."""
    out = []
    for row in _rows(chosen, base, open_after):
        seen = _Seen("missing", why=OUT_OF_DATE) if scene is None else row.read(scene)
        out.append(
            Reading(
                name=row.name,
                label=row.label,
                source=row.source,
                result=seen.result,
                before=row.before,
                target=row.target,
                value=seen.value,
                why=seen.why,
                breaks_after=row.breaks_after,
            )
        )
    return out


def _rows(chosen: Mapping[str, Any], base: Mapping[str, Any], open_after: timedelta) -> list[_Row]:
    action, key = chosen["action"], target_key(chosen["target"])
    own = key == base["workload"]
    rolls = own and _changes_spec(chosen)
    if action == ROLLBACK_CHANGE and key == COREDNS:
        return [_dns(base), _dns_pods(base)]
    if action in FOR_INCIDENTS:
        rows = [] if base["node"] is None else [_node(base["node"])]
        rows += [] if base["about"] == "workload" else [*_connected(base), _dns(base)]
        if base["workload"] is None:
            return rows
        if not base["copies"]:
            rows += [_ran(base, only_new=rolls)]
        else:
            rows += [_complete(base) if rolls else _all_ready(base), _enough(base)]
        rows += [_no_sign(open_after)]
        rows += [_new_pods(base)] if rolls else []
        rows += [_scheduled(base)] if action == RAISE_MEMORY_LIMIT else []
        return rows
    if action == ACCEPT_NEW_LABEL:
        rolled = [_complete(base), _new_pods(base), _enough(base)] if rolls else []
        return [_gone(base), _same_nodes(base), *_connected(base), *_kept(base), *rolled]
    if action == ADD_TOLERATION:
        return [_gone(base), _complete(base), _new_pods(base), _enough(base)]
    if action == SCALE_OUT:
        return [_gone(base), _complete(base)]
    if action == RELAX_PDB:
        return [_gone(base), _disruption(base)]
    raise ValueError(f"nobody knows how to judge {action}")


def _changes_spec(chosen: Mapping[str, Any]) -> bool:
    """Whether the change gives the object a new version. Labels and annotations of the object do not."""
    if chosen["operations"] is None:
        return True
    return any(op["op"] != "test" and str(op["path"]).startswith("/spec") for op in chosen["operations"])


# --------------------------------------------- pods


def _emptied(base: Mapping[str, Any], rollout: _Rollout) -> _Seen | None:
    """Somebody has scaled the workload to 0 meanwhile. Without pods nothing shows that the change works."""
    if rollout.wanted or not base["wanted"]:
        return None
    return _Seen("missing", "0 of 0", "The workload was scaled to 0, so nobody can tell.")


def _complete(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        rollout = None if scene.workload is None else _rollout(scene.workload)
        if scene.workload is None or rollout is None:
            return _Seen("missing", why="The workload cannot be read.")
        if (emptied := _emptied(base, rollout)) is not None:
            return emptied
        made, seen = _generations(scene.workload)
        if made <= base["generation"] or seen < made:
            return _Seen("not_met", f"0 of {rollout.wanted}", "The rollout has not started.")
        done = min(rollout.new, rollout.available, rollout.wanted)
        value = f"{done} of {rollout.wanted}"
        if rollout.complete:
            return _Seen("met", value)
        return _Seen("not_met", value, f"Only {value} pods run the new version and are ready.")

    return _Row(
        "rollout_complete",
        "Pods on the new version and ready",
        STATUS,
        read,
        before=f"{base['ready']} of {base['wanted']}",
        target="all",
    )


def _all_ready(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        rollout = None if scene.workload is None else _rollout(scene.workload)
        if rollout is None:
            return _Seen("missing", why="The workload cannot be read.")
        if (emptied := _emptied(base, rollout)) is not None:
            return emptied
        value = f"{rollout.available} of {rollout.wanted}"
        if rollout.available >= rollout.wanted:
            return _Seen("met", value)
        return _Seen("not_met", value, f"Only {value} pods are ready.")

    before = f"{base['ready']} of {base['wanted']}"
    return _Row("pods_ready", "Pods ready", STATUS, read, before=before, target="all")


def _ran(base: Mapping[str, Any], *, only_new: bool) -> _Row:
    """For a CronJob, a Job or a single pod: they have no number of copies that could be complete."""

    def read(scene: Scene) -> _Seen:
        known = set(base["pods"]) if only_new else set()
        pods = [p for p in scene.pods if not p.deleting and p.uid not in known]
        good = sorted(p.key.rpartition("/")[2] for p in pods if p.ready or p.phase == "Succeeded")
        if good:
            return _Seen("met", _several(good))
        kind = "new pod" if only_new else "pod"
        if not pods:  # a CronJob whose next run is hours away says nothing about the change
            return _Seen("missing", "none", f"There has been no {kind} yet, so nobody can tell.")
        return _Seen("not_met", "none", f"No {kind} has run without failing yet.")

    label = "A new pod runs or has ended well" if only_new else "A pod runs or has ended well"
    return _Row("pod_ran", label, STATUS, read, target="at least one")


def _no_sign(open_after: timedelta) -> _Row:
    def read(scene: Scene) -> _Seen:
        found = {
            p.key.rpartition("/")[2]: signs[0].signal
            for p in _living(scene.pods)
            if (signs := pod_observations(p, scene.at, open_after=open_after))
        }
        if not found:
            return _Seen("met", "none")
        value = _several([f"{pod}: {signal}" for pod, signal in sorted(found.items())])
        return _Seen("not_met", value, f"The incident still has signs ({value}).")

    return _Row("no_incident_signal", "No sign of the incident is left", STATUS, read, target="none")


def _new(scene: Scene, base: Mapping[str, Any]) -> list[PodState]:
    known = set(base["pods"])
    return [p for p in _living(scene.pods) if p.uid not in known]


def _new_pods(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        bad = {p.key.rpartition("/")[2]: why for p in _new(scene, base) if (why := _failing(p))}
        if not bad:
            return _Seen("met", "none")
        value = _several([f"{pod}: {why}" for pod, why in sorted(bad.items())])
        return _Seen("not_met", value, f"A new pod fails ({value}).")

    return _Row("new_pods_start", "No new pod fails", STATUS, read, target="none", breaks_after=0)


def _scheduled(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        waiting = sorted(p.key.rpartition("/")[2] for p in _new(scene, base) if p.unschedulable)
        if not waiting:
            return _Seen("met", "none")
        value = _several(waiting)
        return _Seen("not_met", value, f"No node has room for a new pod ({value}).")

    return _Row(
        "new_pods_scheduled",
        "No new pod waits for a node",
        STATUS,
        read,
        target="none",
        breaks_after=NO_NODE_S,
    )


def _enough(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        rollout = None if scene.workload is None else _rollout(scene.workload)
        if scene.workload is None or rollout is None:
            return _Seen("missing", why="The workload cannot be read.")
        value = str(rollout.available)
        # Fewer pods than before are fine when somebody, or an autoscaler, wants fewer now.
        needed = min(base["available"], rollout.wanted) - _may_be_missing(scene.workload)
        if rollout.available >= needed:
            return _Seen("met", value)
        return _Seen("not_met", value, f"Only {value} pods are available, {base['available']} were before.")

    return _Row(
        "enough_pods",
        "No more pods missing than in a normal rollout",
        STATUS,
        read,
        before=str(base["available"]),
        target="as before, less what the rollout may take",
        breaks_after=FEWER_PODS_S,
    )


# --------------------------------------------- nodes


def _node(name: str) -> _Row:
    def read(scene: Scene) -> _Seen:
        if name in scene.ready_nodes:
            return _Seen("met", "Ready")
        return _Seen("not_met", "not Ready", f"The node {name} is not Ready.")

    return _Row("node_ready", f"The node {name} is Ready", STATUS, read, target="Ready")


def _watched(scene: Scene, base: Mapping[str, Any]) -> list[str]:
    """The nodes that were Ready before the change and still exist."""
    return [n for n in base["nodes"] if n in scene.nodes]


def _ratio(
    name: str, label: str, wrong: str, base: Mapping[str, Any], of: Callable[[Report], float | None]
) -> _Row:
    def read(scene: Scene) -> _Seen:
        nodes = _watched(scene, base)
        known = {n: r for n in nodes if (r := of(scene.reports.get(n, Report()))) is not None}
        silent = [n for n in nodes if n not in known]
        low = [n for n, r in known.items() if r < GOOD_RATIO]
        lowest = min(known, key=lambda n: (known[n], n), default=None)
        value = None if lowest is None else f"{_percent(known[lowest])} on {lowest}"
        if low:
            return _Seen("not_met", value, f"{wrong} on {_several(low)}: {value}.")
        if silent or lowest is None:
            return _Seen("missing", value, f"There is no fresh report from {_several(silent) or 'any node'}.")
        return _Seen("met", value)

    return _Row(name, label, REPORTS, read, target=f"at least {_percent(GOOD_RATIO)} on every node")


def _dns(base: Mapping[str, Any]) -> _Row:
    return _ratio("dns", "Names resolve on every node", "Names do not resolve", base, lambda r: r.dns)


def _connected(base: Mapping[str, Any]) -> list[_Row]:
    """A single node has no other node to reach."""
    if len(base["nodes"]) < 2:
        return []
    label, wrong = "Every node reaches the others", "Other nodes are not reached"
    return [_ratio("cross_node", label, wrong, base, lambda r: r.cross_node)]


def _kept(base: Mapping[str, Any]) -> list[_Row]:
    before: Mapping[str, float] = base["cross_node"]

    def read(scene: Scene) -> _Seen:
        fell = {
            n: now
            for n in _watched(scene, base)
            if n in before
            and (now := scene.reports.get(n, Report()).cross_node) is not None
            and before[n] - now > FALL + 1e-9
        }
        if not fell:
            return _Seen("met", "none")
        value = _several(
            [f"{n}: {_percent(before[n])} to {_percent(now)}" for n, now in sorted(fell.items())]
        )
        return _Seen("not_met", value, f"A node reaches fewer nodes than before ({value}).")

    if len(base["nodes"]) < 2:
        return []
    label = "No node lost its connection"
    return [_Row("cross_node_kept", label, REPORTS, read, target="none", breaks_after=LOST_NODE_S)]


def _dns_pods(base: Mapping[str, Any]) -> _Row:
    known = set(base["dns_pods"])

    def read(scene: Scene) -> _Seen:
        pods = _living(scene.dns_pods)
        lost = sorted(p.key.rpartition("/")[2] for p in pods if p.uid in known and not p.ready)
        value = f"{sum(p.ready is True for p in pods)} ready"
        if lost:
            return _Seen(
                "not_met", value, f"A CoreDNS pod that was ready is not ready now ({_several(lost)})."
            )
        return _Seen("met", value)

    return _Row(
        "dns_pods",
        "The CoreDNS pods stay ready",
        STATUS,
        read,
        before=f"{len(known)} ready",
        target="as before",
        breaks_after=0,
    )


# --------------------------------------------- the finding


def _gone(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        if scene.findings is None:
            return _Seen("missing", why="The analyzer cannot tell whether the finding is gone.")
        # The same risk may come back under another id, when the change moved it to another field.
        if base["finding"] in scene.findings or set(scene.findings) - set(base["findings"] or ()):
            return _Seen("not_met", "reported", "The analyzer still reports the finding.")
        return _Seen("met", "gone")

    return _Row("finding_gone", "The finding is gone", ANALYZER, read, before="reported", target="gone")


def _same_nodes(base: Mapping[str, Any]) -> _Row:
    before: Mapping[str, Sequence[str]] = base["selected"] or {}
    count = len({n for nodes in before.values() for n in nodes})

    def read(scene: Scene) -> _Seen:
        if scene.selected is None or not before:
            return _Seen("missing", why="The selected nodes cannot be read.")
        known = set(_watched(scene, base))  # a node that came or went meanwhile says nothing
        now = {f: set(scene.selected.get(f) or ()) for f in before}
        value = f"{len({n for nodes in now.values() for n in nodes})} nodes"
        wrong = sorted({n for f, nodes in before.items() for n in (set(nodes) ^ now[f]) & known})
        if wrong:
            return _Seen("not_met", value, f"The selection changed for {_several(wrong)}.")
        return _Seen("met", value)

    text = f"{count} nodes"
    return _Row("same_nodes", "The same nodes are selected", ANALYZER, read, before=text, target=text)


def _disruption(base: Mapping[str, Any]) -> _Row:
    def read(scene: Scene) -> _Seen:
        if scene.target is None:
            return _Seen("missing", why="The PodDisruptionBudget cannot be read.")
        made, seen = _generations(scene.target)
        if made <= base["generation"] or seen < made:
            return _Seen("not_met", None, "The budget has not been computed for the change yet.")
        allowed = int((scene.target.get("status") or {}).get("disruptionsAllowed") or 0)
        if allowed >= 1:
            return _Seen("met", str(allowed))
        return _Seen("not_met", "0", "The budget still allows no disruption.")

    before = base["disruptions_allowed"]
    return _Row(
        "disruption_allowed",
        "The budget allows a disruption",
        STATUS,
        read,
        before=None if before is None else str(before),
        target="at least 1",
    )


# --------------------------------------------- words


def _several(names: Sequence[str]) -> str:
    """At most three, and how many more."""
    more = len(names) - MAX_NAMES
    return ", ".join(names[:MAX_NAMES]) + (f" and {more} more" if more > 0 else "")


def _percent(ratio: float) -> str:
    return f"{math.floor(ratio * 100 + 1e-9)}%"  # 89.9% is not 90%


# ---------------------------------------------------------------- not fixed, but better


def helped(chosen: Mapping[str, Any], base: Mapping[str, Any], scene: Scene | None) -> bool:
    """More pods work than before the change, but not all, and none of them fails."""
    if scene is None or scene.workload is None or chosen["action"] not in FOR_INCIDENTS:
        return False
    rollout, pods = _rollout(scene.workload), _living(scene.pods)
    if rollout is None or any(_failing(p) for p in pods):
        return False
    return bool(base["ready"] < rollout.ready < rollout.wanted)
