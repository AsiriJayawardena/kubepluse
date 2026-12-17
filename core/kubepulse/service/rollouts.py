"""Rollout tracking: the node history and the RolloutMonitor controller (crds.md "RolloutMonitor";
data-formats §5 "Rollout evaluation"; api.md "Rollouts").

`NodeHistory` runs on every replica (so a leader change keeps it). It is a cluster-cache listener:
Node, NodeReport and NodeFacts events become the node-list snapshots that
`runtime.rollout.build_rollout_context` reads, stamped with the event time. A snapshot is added only
when a node's tracked state changes, and the first list of each resource builds one baseline
snapshot. Bounds: the last `HISTORY_SECONDS`, extended back to an hour before the watched
rollout's start (`pin`), plus the newest older snapshot as the baseline; at most `MAX_SNAPSHOTS`.
The listener runs on informer threads and only does dictionary work under its own lock.

`RolloutTracker` runs on the leader, inside the evaluation loop (`service/detections.py`), and
orchestrates library calls only:

    plan     (event loop)    the RolloutMonitors in the cache and the rollouts in the store ->
                             which rollout to watch (one at a time), its RolloutSpec, the stored
                             steps the history cannot show, the hysteresis state to restore
    context  (the loop's ONE worker thread)   engine.build_context(history, spec=..., ...)
    ...                      the window is scored with that context (detections.py)
    apply    (event loop)    store (rollout, steps, recommendation) -> CR status -> SSE, metrics

- autoDetect: with no monitor to watch, a rollout start found in the history creates one (unless
  its id is already stored, whatever its phase).
- A monitor someone created is the rollout's spec; the newest unfinished monitor wins and older
  ones are aborted (`Superseded`). A watched monitor that is deleted aborts its rollout.
- `ctx.ended_at` marks the rollout Completed; the next window is always-on again.
- Status follows the store, written after it: a failed patch is repeated in the next window, and a
  finished rollout whose monitor shows another phase is re-patched from the store row.
- The recommender's hysteresis state is stored with the rollout and restored at the first scored
  window of a leader term.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, cast

from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.frame import iso
from kubepulse.runtime.recommend import LEVELS, HysteresisState
from kubepulse.runtime.rollout import (
    MAX_RETRO_SECONDS,
    NodeListSnapshot,
    NodeState,
    RolloutSpec,
    StepEvent,
    epoch,
)
from kubepulse.runtime.types import Action, RolloutContext, StepKind
from kubepulse.service.cache import CacheEvent, ClusterCache
from kubepulse.service.crds import API_VERSION, NODE_FACTS, NODE_REPORTS, ROLLOUT_MONITORS
from kubepulse.service.kube import KubeApiError, KubeClient
from kubepulse.service.metrics import RECOMMENDATION, ROLLOUT_WINDOWS, ROLLOUTS_ACTIVE
from kubepulse.service.settings import RuntimeConfig
from kubepulse.store.repo import STEP_KIND_ORDER, Store

log = logging.getLogger(__name__)

NODES: Final = "nodes"
CONTROL_PLANE_LABELS: Final = ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")
HISTORY_SECONDS: Final = 2 * 3600.0
MAX_SNAPSHOTS: Final = 20_000
TOUCH_SECONDS: Final = 300.0
CLUSTER_API_GROUP: Final = "cluster.x-k8s.io"
MANAGED_BY: Final = "app.kubernetes.io/managed-by"
MANAGER: Final = "kubepulse-core"
SPEC_VERSION: Final = re.compile(r"^1\.[0-9]{1,2}$")
FINISHED: Final = frozenset({"Completed", "Aborted"})
MAX_REASONS: Final = 100  # the CRD's maxItems for status.recommendation.reasons
CREATE_GRACE_SECONDS: Final = 120.0  # a monitor core just created may not be in the cache yet
PATCH_TIMEOUT: Final = 10.0
Publish = Callable[[str, Mapping[str, Any]], None]


# ---------------------------------------------------------------- the node history


def _node_ready(node: Mapping[str, Any]) -> bool | None:
    conditions = (node.get("status") or {}).get("conditions")
    for cond in conditions if isinstance(conditions, list) else []:
        if isinstance(cond, Mapping) and cond.get("type") == "Ready":
            return cond.get("status") == "True"
    return None


def _node_fields(node: Mapping[str, Any]) -> tuple[str, bool, bool | None, bool]:
    labels = (node.get("metadata") or {}).get("labels") or {}
    info = (node.get("status") or {}).get("nodeInfo") or {}
    version = info.get("kubeletVersion") if isinstance(info, Mapping) else None
    return (
        version if isinstance(version, str) else "",
        bool((node.get("spec") or {}).get("unschedulable")),
        _node_ready(node),
        isinstance(labels, Mapping) and any(label in labels for label in CONTROL_PLANE_LABELS),
    )


def _report_fields(report: Mapping[str, Any]) -> tuple[bool | None, tuple[str, ...]]:
    window = (report.get("status") or {}).get("upgradeWindow")
    if not isinstance(window, Mapping):
        return None, ()  # absent section: unknown (crds.md, NodeReport)
    active = window.get("active")
    reasons = window.get("reasons")
    return (
        active if isinstance(active, bool) else None,
        tuple(r for r in reasons if isinstance(r, str)) if isinstance(reasons, list) else (),
    )


def _static_images(facts: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    pods = (facts.get("status") or {}).get("static_pods")
    if not isinstance(pods, list):
        return ()  # null or absent: unknown, never read as a change
    return tuple(
        sorted(
            {
                (pod["component"], pod["image"])
                for pod in pods
                if isinstance(pod, Mapping)
                and isinstance(pod.get("component"), str)
                and isinstance(pod.get("image"), str)
            }
        )
    )


class NodeHistory:
    """Node-list snapshots for the rollout context, fed by cache events (module docstring)."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        retention_seconds: float = HISTORY_SECONDS,
        max_snapshots: int = MAX_SNAPSHOTS,
    ) -> None:
        self.clock = clock
        self.retention_seconds = retention_seconds
        self.max_snapshots = max_snapshots
        self.dropped = 0  # snapshots dropped by the size cap
        self._lock = threading.Lock()
        self._nodes: dict[str, tuple[str, bool, bool | None, bool]] = {}
        self._reports: dict[str, tuple[bool | None, tuple[str, ...]]] = {}
        self._facts: dict[str, tuple[tuple[str, str], ...]] = {}
        self._states: dict[str, NodeState] = {}
        self._snapshots: deque[NodeListSnapshot] = deque()
        self._assembling = False  # the last snapshot is the baseline still being built from first lists
        self._pin: float | None = None

    def on_cache_event(self, event: CacheEvent) -> None:
        """Cache listener (informer threads)."""
        resource = event.resource
        if resource not in (NODES, NODE_REPORTS.name, NODE_FACTS.name):
            return
        metadata = event.obj.get("metadata")
        name = metadata.get("name") if isinstance(metadata, Mapping) else None
        if not isinstance(name, str) or not name:
            return
        deleted = event.type == "DELETED"
        with self._lock:
            if resource == NODES:
                if deleted:
                    self._nodes.pop(name, None)
                else:
                    self._nodes[name] = _node_fields(event.obj)
            elif resource == NODE_REPORTS.name:
                if deleted:
                    self._reports.pop(name, None)
                else:
                    self._reports[name] = _report_fields(event.obj)
            elif deleted:
                self._facts.pop(name, None)
            else:
                self._facts[name] = _static_images(event.obj)
            state = self._state_of(name)
            if state == self._states.get(name):
                return
            if state is None:
                del self._states[name]
            else:
                self._states[name] = state
            self._record(self.clock(), assembling=event.initial)

    def _state_of(self, name: str) -> NodeState | None:
        node = self._nodes.get(name)
        if node is None:
            return None
        version, unschedulable, ready, control_plane = node
        window, reasons = self._reports.get(name, (None, ()))
        return NodeState(
            name=name,
            kubelet_version=version,
            unschedulable=unschedulable,
            ready=ready,
            control_plane=control_plane,
            upgrade_window=window,
            upgrade_reasons=reasons,
            static_pod_images=self._facts.get(name, ()),
        )

    def _record(self, ts: float, *, assembling: bool) -> None:
        snapshot = NodeListSnapshot(ts, tuple(self._states[k] for k in sorted(self._states)))
        if assembling and self._assembling and self._snapshots:
            self._snapshots[-1] = snapshot
        else:
            self._snapshots.append(snapshot)
        self._assembling = assembling
        self._prune(ts)

    def _prune(self, now: float) -> None:
        keep_from = now - self.retention_seconds
        if self._pin is not None:
            keep_from = min(keep_from, self._pin)
        snapshots = self._snapshots
        while len(snapshots) >= 2 and snapshots[1].ts < keep_from:
            snapshots.popleft()  # the newest snapshot before `keep_from` stays as the baseline
        while len(snapshots) > self.max_snapshots:
            snapshots.popleft()
            self.dropped += 1

    def pin(self, since: float | None) -> None:
        """Keep everything from `since` on (the watched rollout's start minus an hour); None = unpin."""
        with self._lock:
            self._pin = since

    def touch(self, now: float, *, every: float = TOUCH_SECONDS) -> None:
        """Add a copy of the current state when nothing changed for `every` seconds, so a monitor
        created in a quiet cluster has a snapshot after its start and can end."""
        with self._lock:
            if self._snapshots and now - self._snapshots[-1].ts >= every:
                self._record(now, assembling=False)

    def snapshots(self) -> list[NodeListSnapshot]:
        with self._lock:
            return list(self._snapshots)

    def first_ts(self) -> float | None:
        with self._lock:
            return self._snapshots[0].ts if self._snapshots else None

    def __len__(self) -> int:
        with self._lock:
            return len(self._snapshots)


# ---------------------------------------------------------------- documents


def hysteresis_doc(state: HysteresisState) -> dict[str, Any]:
    return {
        "action": state.action,
        "since": state.since,
        "levels": list(state.levels),
        "reasons": list(state.reasons),
    }


def hysteresis_state(doc: Any) -> HysteresisState | None:
    """A stored hysteresis state, or None when there is none or it does not parse."""
    if not isinstance(doc, Mapping):
        return None
    action, levels = doc.get("action"), doc.get("levels")
    reasons, since = doc.get("reasons"), doc.get("since")
    if action not in LEVELS or not isinstance(levels, list) or any(v not in LEVELS for v in levels):
        return None
    if not isinstance(reasons, list) or not all(isinstance(r, str) for r in reasons):
        return None
    return HysteresisState(
        action=cast(Action, action),
        since=since if isinstance(since, str) else None,
        levels=tuple(cast(Action, v) for v in levels),
        reasons=tuple(reasons),
    )


def _version_part(version: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", version.lower()).strip("-") or "unknown"


def monitor_name(ctx: RolloutContext) -> str:
    """`r-<start date>-<from>-to-<to>-<4 hex of the id>` (crds.md), at most 63 characters."""
    base = f"r-{ctx.started_at[:10]}-{_version_part(ctx.from_version)}-to-{_version_part(ctx.to_version)}"
    return f"{base[:58].rstrip('-')}-{ctx.rollout_id.removeprefix('r_')[:4]}"


def monitor_body(name: str, ctx: RolloutContext) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if SPEC_VERSION.match(ctx.from_version) and SPEC_VERSION.match(ctx.to_version):
        spec = {"fromVersion": ctx.from_version, "toVersion": ctx.to_version}
    return {
        "apiVersion": API_VERSION,
        "kind": ROLLOUT_MONITORS.kind,
        "metadata": {"name": name, "labels": {MANAGED_BY: MANAGER}},
        "spec": spec,
    }


def healthy_condition(
    previous: Any, *, recommendation: Mapping[str, Any] | None, now: str, superseded: bool = False
) -> dict[str, Any]:
    """The `Healthy` condition (crds.md); `lastTransitionTime` moves only when the status changes."""
    if superseded:
        status, reason, message = "Unknown", "Superseded", "a newer RolloutMonitor is watched instead"
    elif recommendation is None:
        status, reason = "Unknown", "NotEvaluated"
        message = "no recommendation yet: no metrics store is configured, or it has not answered"
    else:
        action = str(recommendation["action"])
        risk = float(recommendation["risk"])
        reasons = [str(r) for r in recommendation.get("reasons") or []]
        if action == "continue":
            status, reason, message = "True", "Continue", f"risk {risk:.2f}"
        else:
            status, reason = "False", action.capitalize()
            message = f"risk {risk:.2f}; detections: {', '.join(reasons[:5]) or 'none this window'}"
    last = now
    for cond in previous if isinstance(previous, list) else []:
        if isinstance(cond, Mapping) and cond.get("type") == "Healthy" and cond.get("status") == status:
            last = str(cond.get("lastTransitionTime") or now)
    return {
        "type": "Healthy",
        "status": status,
        "reason": reason,
        "message": message,
        "lastTransitionTime": last,
    }


def monitor_status(
    *,
    phase: str,
    generation: int | None,
    ctx: RolloutContext,
    current: Mapping[str, Any] | None,
    recommendation: Mapping[str, Any] | None,
    previous_conditions: Any,
    now: str,
) -> dict[str, Any]:
    """The RolloutMonitor status (crds.md). None values are deleted by the merge patch."""
    rec: dict[str, Any] | None = None
    if recommendation is not None:
        rec = {
            "action": recommendation["action"],
            "risk": round(float(recommendation["risk"]), 4),
            "since": (recommendation.get("hysteresis") or {}).get("since"),
            "reasons": [str(r) for r in recommendation.get("reasons") or []][:MAX_REASONS],
        }
    return {
        "phase": phase,
        "observedGeneration": generation,
        "rolloutKind": ctx.kind,
        "rolloutId": ctx.rollout_id,
        "cohorts": {
            "upgraded": len(ctx.cohorts.get("upgraded", ())),
            "pending": len(ctx.cohorts.get("pending", ())),
        },
        "currentStep": (
            {"node": current["node"], "kind": current["kind"], "start": current["ts_start"]}
            if current
            else None
        ),
        "recommendation": rec,
        "conditions": [healthy_condition(previous_conditions, recommendation=recommendation, now=now)],
    }


def _clean(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _clean(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def status_matches(cached: Mapping[str, Any], desired: Mapping[str, Any]) -> bool:
    """Does the object's status already hold `desired` (None = the key is absent)?"""
    for key, value in desired.items():
        if value is None:
            if cached.get(key) is not None:
                return False
        elif _clean(cached.get(key)) != _clean(value):
            return False
    return True


def fingerprint(status: Mapping[str, Any]) -> str:
    return json.dumps(status, sort_keys=True, separators=(",", ":"), default=str)


def _name(obj: Mapping[str, Any] | None) -> str | None:
    name = ((obj or {}).get("metadata") or {}).get("name")
    return name if isinstance(name, str) and name else None


def _uid(obj: Mapping[str, Any] | None) -> str | None:
    uid = ((obj or {}).get("metadata") or {}).get("uid")
    return uid if isinstance(uid, str) and uid else None


def _generation(obj: Mapping[str, Any] | None) -> int | None:
    generation = ((obj or {}).get("metadata") or {}).get("generation")
    return generation if isinstance(generation, int) and not isinstance(generation, bool) else None


def _managed(obj: Mapping[str, Any] | None) -> bool:
    labels = ((obj or {}).get("metadata") or {}).get("labels") or {}
    return isinstance(labels, Mapping) and labels.get(MANAGED_BY) == MANAGER


def creation_time(obj: Mapping[str, Any]) -> float | None:
    stamp = (obj.get("metadata") or {}).get("creationTimestamp")
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _spec_version(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _summary(values: Mapping[str, Any]) -> tuple[Any, ...]:
    """What `rollout.updated` reports a change of."""
    cohorts = values.get("cohorts") or {}
    step = values.get("current_step") or {}
    return (
        values.get("phase"),
        values.get("kind"),
        values.get("from_version"),
        values.get("to_version"),
        len(cohorts.get("upgraded") or []),
        len(cohorts.get("pending") or []),
        step.get("id"),
        step.get("ts_end"),
        values.get("action"),
    )


def updated_event(values: Mapping[str, Any]) -> dict[str, Any]:
    """SSE `rollout.updated` data (api.md, "Rollouts")."""
    cohorts = values.get("cohorts") or {}
    return {
        "id": values["id"],
        "name": values.get("cr_name"),
        "phase": values.get("phase"),
        "kind": values.get("kind"),
        "action": values.get("action"),
        "cohorts": {
            "upgraded": len(cohorts.get("upgraded") or []),
            "pending": len(cohorts.get("pending") or []),
        },
    }


# ---------------------------------------------------------------- the tracker


@dataclass(frozen=True)
class RolloutPlan:
    """What one window evaluates, decided on the event loop before any engine call.

    `spec` None with `auto`: look for a rollout start in the node history (autoDetect).
    """

    spec: RolloutSpec | None
    auto: bool
    row: Mapping[str, Any] | None = None  # the stored rollout being watched
    monitor: Mapping[str, Any] | None = None  # its RolloutMonitor, when the cache has it
    events: tuple[StepEvent, ...] = ()  # stored steps the history cannot show (after a restart)
    cluster_api: bool = False
    known: frozenset[str] = frozenset()  # rollout ids already stored: never restarted by autoDetect
    restore: HysteresisState | None = None
    reset: bool = False  # a new monitor under the name of an older stored one


class RolloutTracker:
    """The RolloutMonitor controller (module docstring). Leader only; driven by `DetectionLoop`."""

    def __init__(
        self,
        runtime: RuntimeConfig,
        *,
        cache: ClusterCache,
        store: Store,
        kube: KubeClient,
        history: NodeHistory,
        publish: Publish,
    ) -> None:
        self.auto_detect = runtime.auto_detect
        self.cache = cache
        self.store = store
        self.kube = kube
        self.history = history
        self.publish = publish
        self.watching: str | None = None  # the rollout watched in the last window
        self._restored: set[str] = set()  # rollouts whose hysteresis this term has taken over
        self._written: dict[str, str] = {}  # monitor name -> fingerprint of the last status patched
        self._created: dict[str, float] = {}  # monitor name -> when this process created it
        self._series: set[str] = set()  # rollout ids with kubepulse_core_recommendation series
        self._warned_no_crd = False

    # ------------------------------------------------------------ leader terms

    def start_term(self) -> None:
        """A new leader term: the hysteresis is taken over from the store again."""
        self._restored.clear()

    def stop_term(self) -> None:
        self._idle()

    # ------------------------------------------------------------ plan (event loop)

    async def plan(self, now: float) -> RolloutPlan | None:
        """Decide what to watch this window; None until the cache has synced."""
        if not self.cache.synced():
            return None
        crd = self.cache.has_resource(ROLLOUT_MONITORS.name)
        monitors: dict[str, Mapping[str, Any]] = {}
        if crd:
            for obj in self.cache.list_objects(ROLLOUT_MONITORS.name):
                name = _name(obj)
                if name is not None:
                    monitors[name] = obj
        cluster_api = any(r.group == CLUSTER_API_GROUP for r in self.cache.resources())
        rows = await asyncio.to_thread(self.store.rollout_rows)
        by_name: dict[str, dict[str, Any]] = {}
        for row in rows:  # oldest start first: the newest row per name wins
            if row["cr_name"]:
                by_name[row["cr_name"]] = row

        candidates: list[tuple[float, str, dict[str, Any] | None, Mapping[str, Any] | None]] = []
        for row in rows:
            if row["phase"] != "Watching":
                continue
            cr_name = row["cr_name"]
            watched = monitors.get(cr_name) if cr_name else None
            if cr_name and crd and not self._recently_created(cr_name, now):
                replaced = bool(
                    watched is not None and row["cr_uid"] and _uid(watched) not in (None, row["cr_uid"])
                )
                if watched is None or replaced:
                    await self._end(row, now, reason="MonitorDeleted", patch=False)
                    continue
            candidates.append((epoch(row["started_at"]), row["id"], row, watched))
        resets: set[str] = set()
        for name, unwatched in monitors.items():
            stored = by_name.get(name)
            if stored is not None and stored["cr_uid"] and _uid(unwatched) not in (None, stored["cr_uid"]):
                stored = None  # a new object under the name of an older one
                resets.add(name)
            if stored is not None:
                continue  # watched above, or finished (its status is repaired below)
            if (unwatched.get("status") or {}).get("phase") in FINISHED:
                continue
            candidates.append((creation_time(unwatched) or now, name, None, unwatched))

        candidates.sort(key=lambda c: (c[0], c[1]))
        chosen = candidates[-1] if candidates else None
        for _, _, older_row, older_monitor in candidates[:-1]:
            await self._supersede(older_row, older_monitor, now)
        active = chosen[2]["id"] if chosen is not None and chosen[2] is not None else None
        await self._repair(monitors, by_name, active)

        known = frozenset(str(r["id"]) for r in rows)
        if chosen is None:
            self.history.pin(None)
            return RolloutPlan(spec=None, auto=self.auto_detect, cluster_api=cluster_api, known=known)
        _, _, current, monitor = chosen
        if current is not None and (current["origin"] == "auto" or monitor is None):
            spec = self._stored_spec(current)
        else:
            assert monitor is not None  # noqa: S101 - a candidate has a row or a monitor
            spec = self._monitor_spec(monitor, current, now)
        events: tuple[StepEvent, ...] = ()
        restore = None
        if current is not None:
            events = await self._carried_steps(current["id"])
            if current["id"] not in self._restored:
                restore = hysteresis_state(current.get("hysteresis"))
        start = spec.started_at if spec.started_at is not None else spec.created_at
        self.history.pin(start - MAX_RETRO_SECONDS)
        return RolloutPlan(
            spec=spec,
            auto=False,
            row=current,
            monitor=monitor,
            events=events,
            cluster_api=cluster_api,
            known=known,
            restore=restore,
            reset=monitor is not None and _name(monitor) in resets,
        )

    def _recently_created(self, name: str, now: float) -> bool:
        created = self._created.get(name)
        return created is not None and now - created < CREATE_GRACE_SECONDS

    @staticmethod
    def _stored_spec(row: Mapping[str, Any]) -> RolloutSpec:
        """An auto-detected rollout (or one whose monitor the cache lacks) keeps its stored start,
        versions and id, so a restart or a new leader rebuilds the same context."""
        started = epoch(row["started_at"])
        return RolloutSpec(
            name=row["cr_name"] or row["id"],
            created_at=started,
            from_version=row["from_version"] or None,
            to_version=row["to_version"] or None,
            rollout_id=row["id"],
            started_at=started,
        )

    @staticmethod
    def _monitor_spec(monitor: Mapping[str, Any], row: Mapping[str, Any] | None, now: float) -> RolloutSpec:
        """A monitor someone created: its own versions as written, else what was derived before."""
        spec = monitor.get("spec") or {}
        status = monitor.get("status") or {}
        name = _name(monitor) or "rollout"
        created = creation_time(monitor)
        stored_id = status.get("rolloutId") if isinstance(status.get("rolloutId"), str) else None
        return RolloutSpec(
            name=name,
            created_at=created if created is not None else now,
            from_version=_spec_version(spec.get("fromVersion")) or ((row or {}).get("from_version") or None),
            to_version=_spec_version(spec.get("toVersion")) or ((row or {}).get("to_version") or None),
            rollout_id=row["id"] if row is not None else stored_id,
            started_at=epoch(row["started_at"]) if row is not None else None,
        )

    async def _carried_steps(self, rollout_id: str) -> tuple[StepEvent, ...]:
        """Stored steps that began before the node history did (after a restart), as explicit step
        events; one still open is closed where the history starts (data-formats §5)."""
        first = self.history.first_ts()
        steps = await asyncio.to_thread(self.store.rollout_steps, rollout_id)
        out: list[StepEvent] = []
        for step in steps:
            start = epoch(step["ts_start"])
            if first is not None and start > first:
                continue
            if step["kind"] not in STEP_KIND_ORDER:
                continue
            end = epoch(step["ts_end"]) if step.get("ts_end") else first
            out.append(
                StepEvent(kind=cast(StepKind, step["kind"]), node=step["node"], ts_start=start, ts_end=end)
            )
        return tuple(out)

    async def _end(self, row: dict[str, Any], now: float, *, reason: str, patch: bool) -> None:
        """Abort a stored rollout (`Superseded`, `MonitorDeleted`)."""
        status = dict(row.get("status") or {})
        status["phase"] = "Aborted"
        if reason == "Superseded":
            status["conditions"] = [
                healthy_condition(
                    status.get("conditions"), recommendation=None, now=iso(now), superseded=True
                )
            ]
        values = {
            "phase": "Aborted",
            "reason": reason,
            "ended_at": row.get("ended_at") or iso(now),
            "status": status,
        }
        await asyncio.to_thread(self.store.update_rollout, row["id"], **values)
        row.update(values)
        log.info("rollout %s aborted (%s)", row["id"], reason)
        if patch and row["cr_name"]:
            await self._patch(row["cr_name"], status)
        self.publish("rollout.updated", updated_event(row))
        self._drop_series(row["id"])

    async def _supersede(
        self, row: dict[str, Any] | None, monitor: Mapping[str, Any] | None, now: float
    ) -> None:
        if row is not None:
            await self._end(row, now, reason="Superseded", patch=True)
            return
        name = _name(monitor)
        if name is None:
            return
        previous = ((monitor or {}).get("status") or {}).get("conditions")
        await self._patch(
            name,
            {
                "phase": "Aborted",
                "observedGeneration": _generation(monitor),
                "conditions": [
                    healthy_condition(previous, recommendation=None, now=iso(now), superseded=True)
                ],
            },
        )

    async def _repair(
        self,
        monitors: Mapping[str, Mapping[str, Any]],
        by_name: Mapping[str, Mapping[str, Any]],
        active: str | None,
    ) -> None:
        """Re-patch monitors whose stored rollout has finished but whose status says otherwise."""
        for name, obj in monitors.items():
            row = by_name.get(name)
            if row is None or row["id"] == active or row["phase"] not in FINISHED:
                continue
            if row["cr_uid"] and _uid(obj) not in (None, row["cr_uid"]):
                continue
            desired = row.get("status")
            if isinstance(desired, Mapping) and desired:
                await self._sync_status(name, desired, obj)

    # ------------------------------------------------------------ context (worker thread)

    def context(self, engine: RuntimeEngine, now: float, plan: RolloutPlan) -> RolloutContext | None:
        """This window's rollout context. Blocking: ONLY on the evaluation loop's worker thread,
        which is the one thread that ever touches the engine."""
        self.history.touch(now)
        history = self.history.snapshots()
        if plan.spec is not None:
            ctx = engine.build_context(
                history, spec=plan.spec, step_events=plan.events, cluster_api=plan.cluster_api, now=now
            )
            if ctx is not None and ctx.ended_at is not None:
                engine.recommender.forget(ctx.rollout_id)
            return ctx
        if not plan.auto:
            return None
        ctx = engine.build_context(history, cluster_api=plan.cluster_api, now=now)
        if ctx is None or ctx.ended_at is not None or ctx.rollout_id in plan.known:
            return None
        return ctx

    # ------------------------------------------------------------ apply (event loop)

    async def apply(
        self,
        now: float,
        plan: RolloutPlan,
        ctx: RolloutContext | None,
        *,
        recommendation: Mapping[str, Any] | None = None,
        hysteresis: Mapping[str, Any] | None = None,
        result: str | None = None,
    ) -> None:
        """Store the window, create the monitor of a new auto-detected rollout, patch its status,
        publish SSE and set the metrics. `recommendation` is None when the window was not scored."""
        if ctx is None:
            self._idle()
            return
        row = plan.row
        if row is not None:
            origin = str(row["origin"])
        elif plan.spec is None:
            origin = "auto"
            if await asyncio.to_thread(self.store.get_rollout_row, ctx.rollout_id) is not None:
                self._idle()  # stored meanwhile: never start a stored rollout again
                return
        else:
            origin = "auto" if _managed(plan.monitor) else "user"
        monitor = plan.monitor
        name = (row or {}).get("cr_name") or _name(monitor)
        phase = "Completed" if ctx.ended_at is not None else "Watching"
        previous = (row or {}).get("recommendation")
        if previous is not None and previous.get("rollout_id") != ctx.rollout_id:
            previous = None
        rec = recommendation if recommendation is not None else previous
        steps = [s.to_dict() for s in ctx.steps]
        current = steps[-1] if steps else None
        previous_status = (row or {}).get("status") or (monitor or {}).get("status") or {}
        status = monitor_status(
            phase=phase,
            generation=_generation(monitor) or previous_status.get("observedGeneration"),
            ctx=ctx,
            current=current,
            recommendation=rec,
            previous_conditions=previous_status.get("conditions"),
            now=iso(now),
        )
        values: dict[str, Any] = {
            "id": ctx.rollout_id,
            "cr_name": name,
            "cr_uid": (row or {}).get("cr_uid") or _uid(monitor),
            "origin": origin,
            "phase": phase,
            "reason": None,
            "kind": ctx.kind,
            "from_version": ctx.from_version,
            "to_version": ctx.to_version,
            "started_at": ctx.started_at,
            "ended_at": ctx.ended_at,
            "cohorts": {
                "upgraded": list(ctx.cohorts.get("upgraded", ())),
                "pending": list(ctx.cohorts.get("pending", ())),
            },
            "current_step": current,
            "action": rec["action"] if rec else None,
            "risk": rec["risk"] if rec else None,
            "recommendation": rec,
            "hysteresis": dict(hysteresis) if hysteresis is not None else (row or {}).get("hysteresis"),
            "status": status,
        }
        await asyncio.to_thread(
            self.store.save_rollout, values, steps, recommendation, reset=plan.reset and row is None
        )
        if recommendation is not None:
            self._restored.add(ctx.rollout_id)
        if origin == "auto" and name is None and phase == "Watching":
            name = await self._create_monitor(ctx, now)
            if name is not None:
                values["cr_name"] = name
        if name is not None:
            await self._sync_status(name, status, monitor)

        if row is None or _summary(row) != _summary(values):
            self.publish("rollout.updated", updated_event(values))
        before = (previous or {}).get("action") or "continue"
        if recommendation is not None and recommendation["action"] != before:
            self.publish(
                "recommendation.changed",
                {
                    "rollout_id": ctx.rollout_id,
                    "ts": recommendation.get("ts"),
                    "action": recommendation["action"],
                    "previous": before,
                    "risk": recommendation["risk"],
                    "since": (recommendation.get("hysteresis") or {}).get("since"),
                    "reasons": list(recommendation.get("reasons") or []),
                },
            )
        if phase == "Completed":
            log.info("rollout %s completed", ctx.rollout_id)
            self._drop_series(ctx.rollout_id)
            self._idle()
            return
        self.watching = ctx.rollout_id
        ROLLOUTS_ACTIVE.set(1)
        ROLLOUT_WINDOWS.labels(result=result or "not_scored").inc()
        if rec is not None:
            for action in LEVELS:
                RECOMMENDATION.labels(rollout_id=ctx.rollout_id, action=action).set(
                    1 if action == rec["action"] else 0
                )
            self._series.add(ctx.rollout_id)

    async def _create_monitor(self, ctx: RolloutContext, now: float) -> str | None:
        """Create the RolloutMonitor of an auto-detected rollout; its name is then stored."""
        if not self.cache.has_resource(ROLLOUT_MONITORS.name):
            if not self._warned_no_crd:
                log.info("the RolloutMonitor CRD is not installed: rollouts are tracked in the store only")
                self._warned_no_crd = True
            return None
        name = monitor_name(ctx)
        uid: str | None = None
        try:
            created = await asyncio.to_thread(
                self.kube.request,
                "POST",
                ROLLOUT_MONITORS.path(),
                body=monitor_body(name, ctx),
                timeout=PATCH_TIMEOUT,
            )
            uid = _uid(created) if isinstance(created, Mapping) else None
        except KubeApiError as exc:
            if exc.status != 409:
                log.warning("creating rollout monitor %s failed (%s); retried next window", name, exc.status)
                return None
        except Exception as exc:  # noqa: BLE001 - the window goes on; the next one retries
            log.warning("creating rollout monitor %s failed (%s)", name, exc.__class__.__name__)
            return None
        self._created[name] = now
        await asyncio.to_thread(self.store.update_rollout, ctx.rollout_id, cr_name=name, cr_uid=uid)
        log.info("rollout %s detected: created RolloutMonitor %s", ctx.rollout_id, name)
        return name

    async def _sync_status(
        self, name: str, status: Mapping[str, Any], monitor: Mapping[str, Any] | None
    ) -> None:
        """Patch the status unless this process already wrote it or the object already shows it."""
        mark = fingerprint(status)
        if self._written.get(name) == mark:
            return
        if monitor is not None and status_matches(monitor.get("status") or {}, status):
            self._written[name] = mark
            return
        await self._patch(name, status)

    async def _patch(self, name: str, status: Mapping[str, Any]) -> bool:
        try:
            await asyncio.to_thread(
                self.kube.request,
                "PATCH",
                ROLLOUT_MONITORS.path(name=name) + "/status",
                body={"status": dict(status)},
                content_type="application/merge-patch+json",
                timeout=PATCH_TIMEOUT,
            )
        except KubeApiError as exc:
            if exc.status == 404:
                log.info("rollout monitor %s is gone; status not written", name)
            else:
                log.warning(
                    "rollout monitor %s: status patch failed (%s); retried next window", name, exc.status
                )
            return False
        except Exception as exc:  # noqa: BLE001 - repaired from the store next window
            log.warning("rollout monitor %s: status patch failed (%s)", name, exc.__class__.__name__)
            return False
        self._written[name] = fingerprint(status)
        return True

    # ------------------------------------------------------------ metrics

    def _drop_series(self, rollout_id: str) -> None:
        if rollout_id not in self._series:
            return
        self._series.discard(rollout_id)
        for action in LEVELS:
            with contextlib.suppress(KeyError):
                RECOMMENDATION.remove(rollout_id, action)

    def _idle(self) -> None:
        self.watching = None
        ROLLOUTS_ACTIVE.set(0)
        for rollout_id in list(self._series):
            self._drop_series(rollout_id)
