"""Rollout tracking: the node history and the RolloutMonitor controller (crds.md "RolloutMonitor";
data-formats §5 "Rollout evaluation"; api.md "Rollouts").

`NodeHistory` runs on every replica (so a leader change keeps it). It is a cluster-cache listener:
Node, NodeReport and NodeFacts events become a change log that `runtime.rollout.build_rollout_context`
reads as a `NodeTimeline` (data-formats §5, "Core's node history"): a baseline of every node, then
one entry per tracked change of one node, stamped with the event time (never earlier than the entry
before). The first lists of the resources build the baseline once; while they arrive it is the live
state, copied only when the first change after it comes. Bounds: the last `HISTORY_SECONDS`,
extended back to an hour before the watched rollout's start (`pin`) but never past
`MAX_PIN_SECONDS`; older entries are folded into the baseline; at most `MAX_SNAPSHOTS` entries.
Memory and the context build therefore grow with the number of changes, not changes x nodes.
The listener runs on informer threads and only does dictionary work under its own lock.

Node labels: the history keeps per node only the values of the label keys that some RolloutMonitor's
`spec.cohorts.upgradedSelector` names (it also listens to RolloutMonitor events for that), never all
labels. When the set of keys changes, the baseline and every entry are rewritten: a key no longer
named is dropped, and a newly named key takes each node's current value from the cache
(`node_labels`), the earliest value core knows (data-formats §5 "Core's node history", Labels).

`RolloutTracker` runs on the leader, inside the evaluation loop (`service/detections.py`), and
orchestrates library calls only:

    plan     (event loop)    the RolloutMonitors in the cache and the rollouts in the store ->
                             which rollout to watch (one at a time), its RolloutSpec, the stored
                             steps the history cannot show, the hysteresis state to restore
    context  (the loop's ONE worker thread)   engine.build_context(history, spec=..., ...)
    ...                      the window is scored with that context (detections.py)
    apply    (event loop)    store (rollout, steps, recommendation) -> CR status -> SSE, metrics

- autoDetect: with no monitor to watch, a rollout start found in the history creates one, unless
  its id is already stored or the start falls inside a stored rollout's span (from `MAX_RETRO_SECONDS`
  before its start to its end, or now), whatever that rollout's phase and origin: a deleted monitor
  is never replaced by an auto-detected one for the same rollout (crds.md). Nor is a start that
  continues the newest stored rollout when that one was aborted (`MonitorDeleted`, `Superseded`)
  with the same versions and has not settled (`RolloutPlan.continues`): once nothing is watched the
  history keeps 2 hours, so a slow rollout's later nodes look like a new start (data-formats §5).
  Settling (the End rule on its `to_version`, held through the end grace) is checked each window
  and stored as `settled_at`.
- A monitor's rollout id comes from its name and uid, so a new object under an old name is a new
  rollout and never overwrites the older one's records (data-formats §5 `rollout_id`).
- Creating a monitor whose name is taken (409) reads the object and adopts it only when it is core's
  (the `managed-by` label), its `status.rolloutId` is empty or this rollout's, and it is not being
  deleted; else one other name is tried, then the rollout is tracked in the store only (crds.md,
  "Name taken").
- A monitor someone created is the rollout's spec; the newest unfinished monitor wins and older
  ones are aborted (`Superseded`). A watched monitor that is deleted aborts its rollout.
- The watched monitor's `spec.cohorts.upgradedSelector` (also on a monitor core created) goes into
  the spec each window; one that does not parse is ignored with a warning, once per monitor and
  selector. With a selector, a stored `to_version` that the stored `from_version` is already on (the
  observed versions of a rollout without a target) is not passed back as the target.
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
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final, cast

from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.frame import iso
from kubepulse.runtime.recommend import LEVELS, HysteresisState
from kubepulse.runtime.rollout import (
    MAX_RETRO_SECONDS,
    Frame,
    NodeListSnapshot,
    NodeState,
    NodeTimeline,
    RolloutSpec,
    StepEvent,
    UpgradedSelector,
    epoch,
    upgraded_selector,
    version_matches,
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
MAX_PIN_SECONDS: Final = 24 * 3600.0  # the pin's age cap (data-formats §5)
MAX_SNAPSHOTS: Final = 100_000  # history entries: the baseline plus one per change
TOUCH_SECONDS: Final = 300.0
CLUSTER_API_GROUP: Final = "cluster.x-k8s.io"
MANAGED_BY: Final = "app.kubernetes.io/managed-by"
MANAGER: Final = "kubepulse-core"
SPEC_VERSION: Final = re.compile(r"^1\.[0-9]{1,2}$")
FINISHED: Final = frozenset({"Completed", "Aborted"})
CONTINUED_REASONS: Final = frozenset({"MonitorDeleted", "Superseded"})  # aborted, not finished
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


def cohort_selector(monitor: Mapping[str, Any] | None) -> UpgradedSelector | None:
    """A RolloutMonitor's `spec.cohorts.upgradedSelector` (crds.md "Cohorts from node labels"); None
    when absent. Raises ValueError when it does not parse or is empty."""
    spec = (monitor or {}).get("spec")
    cohorts = spec.get("cohorts") if isinstance(spec, Mapping) else None
    raw = cohorts.get("upgradedSelector") if isinstance(cohorts, Mapping) else None
    return upgraded_selector(raw)


def _selector_keys(monitor: Mapping[str, Any]) -> frozenset[str]:
    """The label keys a monitor's selector names (none when it has none or it does not parse)."""
    try:
        selector = cohort_selector(monitor)
    except ValueError:
        return frozenset()
    return selector.keys() if selector is not None else frozenset()


def _tracked_labels(labels: Any, keys: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """The (key, value) pairs of `labels` for the tracked `keys` (sorted), in key order."""
    if not keys or not isinstance(labels, Mapping):
        return ()
    return tuple((key, value) for key in keys if isinstance(value := labels.get(key), str))


def cache_node_labels(cache: ClusterCache) -> dict[str, Mapping[str, Any]]:
    """Every Node's labels in the cache, by name: the history's `node_labels` (read only when the
    selectors' keys change)."""
    out: dict[str, Mapping[str, Any]] = {}
    for obj in cache.list_objects(NODES):
        metadata = obj.get("metadata")
        if not isinstance(metadata, Mapping):
            continue
        name, labels = metadata.get("name"), metadata.get("labels")
        if isinstance(name, str) and isinstance(labels, Mapping):
            out[name] = labels
    return out


class NodeHistory:
    """The node change log for the rollout context, fed by cache events (module docstring).

    Layout: `_base` is every node at `_base_ts` (None while it is simply `_states`, the current
    state: before the first change and after everything was folded); `_frames` are the entries after
    it, `(ts, ((node, state),))`, or `(ts, ())` for a touch. The frame being assembled from first
    lists (`_open`) gathers its changes in a dict until a later entry closes it.

    `node_labels` returns every Node's current labels by name (core: `cache_node_labels` over its
    cache). It is read only when a selector names a new key; without it, a new key's values are known
    from each node's next event on.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        retention_seconds: float = HISTORY_SECONDS,
        max_snapshots: int = MAX_SNAPSHOTS,
        max_pin_seconds: float = MAX_PIN_SECONDS,
        node_labels: Callable[[], Mapping[str, Mapping[str, Any]]] | None = None,
    ) -> None:
        self.clock = clock
        self.retention_seconds = retention_seconds
        self.max_snapshots = max_snapshots  # entries: the baseline plus one per change
        self.max_pin_seconds = max_pin_seconds
        self.node_labels = node_labels
        self.dropped = 0  # entries folded by the size cap
        self._lock = threading.Lock()
        self._nodes: dict[str, tuple[str, bool, bool | None, bool]] = {}
        self._labels: dict[str, tuple[tuple[str, str], ...]] = {}  # tracked label values (non-empty only)
        self._keys: tuple[str, ...] = ()  # the label keys some monitor's selector names, sorted
        self._monitor_keys: dict[str, frozenset[str]] = {}  # monitor name -> its selector's keys
        self._reports: dict[str, tuple[bool | None, tuple[str, ...]]] = {}
        self._facts: dict[str, tuple[tuple[str, str], ...]] = {}
        self._states: dict[str, NodeState] = {}
        self._base: dict[str, NodeState] | None = None
        self._base_ts: float | None = None
        self._frames: deque[Frame] = deque()
        self._open: dict[str, NodeState | None] | None = None  # the last frame, still being assembled
        self._assembling = False  # the last entry is being built from first lists
        self._pin: float | None = None

    def on_cache_event(self, event: CacheEvent) -> None:
        """Cache listener (informer threads)."""
        resource = event.resource
        if resource not in (NODES, NODE_REPORTS.name, NODE_FACTS.name, ROLLOUT_MONITORS.name):
            return
        metadata = event.obj.get("metadata")
        name = metadata.get("name") if isinstance(metadata, Mapping) else None
        if not isinstance(name, str) or not name:
            return
        deleted = event.type == "DELETED"
        if resource == ROLLOUT_MONITORS.name:
            self._monitor_event(name, frozenset() if deleted else _selector_keys(event.obj))
            return
        name = sys.intern(name)  # one string per node, however many entries name it
        with self._lock:
            if resource == NODES:
                if deleted:
                    self._nodes.pop(name, None)
                    self._labels.pop(name, None)
                else:
                    self._nodes[name] = _node_fields(event.obj)
                    if self._keys:
                        labels = _tracked_labels((event.obj.get("metadata") or {}).get("labels"), self._keys)
                        if labels:
                            self._labels[name] = labels
                        else:
                            self._labels.pop(name, None)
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
            self._record(name, state, initial=event.initial)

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
            labels=self._labels.get(name, ()),
        )

    # ------------------------------------------------------------ the tracked label keys

    def _monitor_event(self, monitor: str, keys: frozenset[str]) -> None:
        """A RolloutMonitor changed: the keys its selector names (none when deleted or none)."""
        with self._lock:
            if keys:
                self._monitor_keys[monitor] = keys
            else:
                self._monitor_keys.pop(monitor, None)
            wanted = tuple(sorted(frozenset().union(*self._monitor_keys.values())))
            if wanted != self._keys:
                self._rekey(wanted)

    def _rekey(self, keys: tuple[str, ...]) -> None:
        """Track `keys` from now on (data-formats §5, Labels): every state in the baseline, the
        entries and the live state drops the keys no longer named and takes the node's current value
        of each newly named key (backfilled: the earliest value core knows). No entry is added.
        O(entries); keys change only when a monitor's selector does. The caller holds the lock."""
        added = set(keys) - set(self._keys)
        self._keys = keys
        current: dict[str, tuple[tuple[str, str], ...]] = {}
        if added and self.node_labels is not None:
            new_keys = tuple(k for k in keys if k in added)
            for name, node_labels in self.node_labels().items():
                pairs = _tracked_labels(node_labels, new_keys)
                if pairs and name in self._nodes:
                    current[sys.intern(name)] = pairs
        kept = frozenset(keys)
        memo: dict[NodeState, NodeState] = {}

        def relabel(name: str, labels: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
            pairs = [pair for pair in labels if pair[0] in kept]
            extra = current.get(name)
            return tuple(sorted([*pairs, *extra])) if extra else tuple(pairs)

        def restate(state: NodeState | None) -> NodeState | None:
            if state is None:
                return None
            done = memo.get(state)
            if done is None:
                labels = relabel(state.name, state.labels)
                done = memo[state] = state if labels == state.labels else replace(state, labels=labels)
            return done

        for name in list(self._nodes):
            labels = relabel(name, self._labels.get(name, ()))
            if labels:
                self._labels[name] = labels
            else:
                self._labels.pop(name, None)
        self._states = {name: cast(NodeState, restate(state)) for name, state in self._states.items()}
        if self._base is not None:
            self._base = {name: cast(NodeState, restate(state)) for name, state in self._base.items()}
        self._frames = deque(
            (ts, tuple((name, restate(state)) for name, state in changes)) for ts, changes in self._frames
        )
        if self._open is not None:
            self._open = {name: restate(state) for name, state in self._open.items()}

    # ------------------------------------------------------------ the log (callers hold the lock)

    def _last_ts(self) -> float | None:
        return self._frames[-1][0] if self._frames else self._base_ts

    def _record(self, name: str, state: NodeState | None, *, initial: bool) -> None:
        """One tracked change. Before the first change and while first lists still arrive with no
        entry after the baseline, the baseline is the live state: no copy, no entry."""
        now = self.clock()
        last = self._last_ts()
        ts = now if last is None or now >= last else last  # a clock stepped back never reorders
        if self._base_ts is None or (initial and self._assembling and not self._frames):
            self._base = None
            self._base_ts = ts
        elif initial and self._assembling and self._open is not None:
            self._open[name] = state  # the entry being assembled takes it, at the latest time
            self._frames[-1] = (ts, ())
        else:
            self._seal()
            if initial:
                self._open = {name: state}
                self._frames.append((ts, ()))
            else:
                self._frames.append((ts, ((name, state),)))
        if state is None:
            self._states.pop(name, None)
        else:
            self._states[name] = state
        self._assembling = initial
        self._prune(ts)

    def _seal(self) -> None:
        """Before a new entry: freeze the baseline (it stops being the live state) and close the
        entry being assembled."""
        if self._base is None:
            self._base = dict(self._states)
        if self._open is not None:
            self._frames[-1] = (self._frames[-1][0], tuple(self._open.items()))
            self._open = None

    def _fold(self) -> None:
        """Apply the oldest entry to the baseline."""
        if self._open is not None and len(self._frames) == 1:
            self._seal()
        ts, changes = self._frames.popleft()
        base = self._base
        assert base is not None  # noqa: S101 - frozen before the first entry
        for name, state in changes:
            if state is None:
                base.pop(name, None)
            else:
                base[name] = state
        self._base_ts = ts
        if not self._frames:
            self._base = None  # nothing after it: the baseline is the live state again

    def _prune(self, now: float) -> None:
        keep_from = now - self.retention_seconds
        if self._pin is not None:
            keep_from = min(keep_from, max(self._pin, now - self.max_pin_seconds))
        while self._frames and self._frames[0][0] < keep_from:
            self._fold()  # the newest state before `keep_from` stays as the baseline
        while self._frames and len(self._frames) + 1 > self.max_snapshots:
            self._fold()
            self.dropped += 1

    # ------------------------------------------------------------ API

    def pin(self, since: float | None) -> None:
        """Keep everything from `since` on (the watched rollout's start minus an hour), but never
        more than `max_pin_seconds` back; None = unpin."""
        with self._lock:
            self._pin = since

    def touch(self, now: float, *, every: float = TOUCH_SECONDS) -> None:
        """Add an entry that changes nothing when nothing changed for `every` seconds, so a monitor
        created in a quiet cluster has a snapshot after its start and can end."""
        with self._lock:
            last = self._last_ts()
            if last is not None and now - last >= every:
                self._seal()
                self._frames.append((now, ()))
                self._assembling = False
                self._prune(now)

    def timeline(self) -> NodeTimeline | None:
        """The history as the builder reads it (a copy: O(nodes + entries)); None while empty."""
        with self._lock:
            if self._base_ts is None:
                return None
            base = dict(self._states if self._base is None else self._base)
            frames = list(self._frames)
            if self._open is not None:
                frames[-1] = (frames[-1][0], tuple(self._open.items()))
            return NodeTimeline(self._base_ts, base, frames)

    def snapshots(self) -> list[NodeListSnapshot]:
        """The snapshot list the history stands for (tests and debugging: O(entries x nodes))."""
        timeline = self.timeline()
        return timeline.snapshots() if timeline is not None else []

    def first_ts(self) -> float | None:
        with self._lock:
            return self._base_ts

    def settled_on(self, version: str) -> bool:
        """Does every current node meet the rollout End rule for `version` (data-formats §5): on it,
        schedulable, not NotReady, no open upgrade window? False without nodes. The caller holds it
        through the end grace."""
        with self._lock:
            states = list(self._states.values())
        return bool(states) and all(
            version_matches(s.kubelet_version, version)
            and not s.unschedulable
            and s.ready is not False
            and s.upgrade_window is not True
            for s in states
        )

    def __len__(self) -> int:
        with self._lock:
            return 0 if self._base_ts is None else len(self._frames) + 1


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


def monitor_name(ctx: RolloutContext, *, digits: int = 4) -> str:
    """`r-<start date>-<from>-to-<to>-<4 hex of the id>` (crds.md), at most 63 characters; `digits`
    8 gives the second name tried when the first is taken."""
    base = f"r-{ctx.started_at[:10]}-{_version_part(ctx.from_version)}-to-{_version_part(ctx.to_version)}"
    return f"{base[: 62 - digits].rstrip('-')}-{ctx.rollout_id.removeprefix('r_')[:digits]}"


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


def reference_seconds(runtime: RuntimeConfig) -> int:
    """The cohort reference period: `preWindows` x `windowSeconds` (data-formats §5, cohort mode)."""
    return runtime.rollout.pre_windows * runtime.window_seconds


def scoring_settings(runtime: RuntimeConfig) -> dict[str, Any]:
    """What `GET /rollouts/{id}` reports of the configuration a rollout is scored with (api.md)."""
    return {
        "thresholds": {"investigate": runtime.thresholds.investigate, "pause": runtime.thresholds.pause},
        "reference_seconds": reference_seconds(runtime),
    }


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
    spans: tuple[tuple[float, float], ...] = ()  # stored rollouts' spans: autoDetect starts nothing in them
    # (from, to) of the newest stored rollout when it was aborted and has not settled: a detected
    # start with the same versions continues it (data-formats §5); None otherwise.
    continues: tuple[str, str] | None = None
    restore: HysteresisState | None = None

    def stored(self, ctx: RolloutContext) -> bool:
        """Is this auto-detected rollout one core has stored (crds.md: never a second monitor)?"""
        if ctx.rollout_id in self.known:
            return True
        start = epoch(ctx.started_at)
        if any(lo <= start <= hi for lo, hi in self.spans):
            return True
        return self.continues is not None and same_upgrade(self.continues, ctx.from_version, ctx.to_version)


def same_upgrade(stored: tuple[str, str], from_version: str, to_version: str) -> bool:
    """Does a detected rollout `from_version -> to_version` have a stored rollout's versions? Its
    target is on the stored one, and its source too when both are known (data-formats §5)."""
    stored_from, stored_to = stored
    if not stored_to or not to_version or not version_matches(to_version, stored_to):
        return False
    return not stored_from or not from_version or version_matches(from_version, stored_from)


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
        self.end_grace = runtime.rollout.end_grace_minutes * 60.0
        self._settling: dict[str, float] = {}  # aborted rollout id -> since when its nodes settled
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
        self._unnamed: set[str] = set()  # rollouts whose monitor names were taken by other objects
        self._bad_selectors: set[tuple[str, str]] = set()  # (monitor, selector) warned about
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
        for name, unwatched in monitors.items():
            stored = by_name.get(name)
            if stored is not None and stored["cr_uid"] and _uid(unwatched) not in (None, stored["cr_uid"]):
                stored = None  # a new object under the name of an older one: a new rollout (own id)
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
            spans = tuple(
                (
                    epoch(r["started_at"]) - MAX_RETRO_SECONDS,
                    epoch(r["ended_at"]) if r.get("ended_at") else now,
                )
                for r in rows
            )
            return RolloutPlan(
                spec=None,
                auto=self.auto_detect,
                cluster_api=cluster_api,
                known=known,
                spans=spans,
                continues=await self._continued(rows, now) if self.auto_detect else None,
            )
        _, _, current, monitor = chosen
        selector = self._selector(monitor)
        if current is not None and (current["origin"] == "auto" or monitor is None):
            spec = self._stored_spec(current, selector)
        else:
            assert monitor is not None  # noqa: S101 - a candidate has a row or a monitor
            spec = self._monitor_spec(monitor, current, now, selector)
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
        )

    async def _continued(self, rows: list[dict[str, Any]], now: float) -> tuple[str, str] | None:
        """(from, to) of the newest stored rollout when it was aborted and has not settled, so a
        detected start with its versions continues it (data-formats §5); None otherwise. Settling is
        the rollout End rule held through the end grace (so the continuation has ended by then); it
        is stored as `settled_at`. The hold is kept in memory and starts again after a restart."""
        if not rows:
            return None
        newest = rows[-1]  # oldest start first
        rollout_id = str(newest["id"])
        to_version = str(newest.get("to_version") or "")
        if (
            newest["phase"] != "Aborted"
            or newest.get("reason") not in CONTINUED_REASONS
            or not to_version
            or newest.get("settled_at")
        ):
            self._settling.clear()
            return None
        continues = str(newest.get("from_version") or ""), to_version
        if not await asyncio.to_thread(self.history.settled_on, to_version):
            self._settling.clear()
            return continues
        since = self._settling.get(rollout_id)
        if since is None:
            self._settling = {rollout_id: now}
            since = now
        if now - since < self.end_grace:
            return continues
        try:
            await asyncio.to_thread(self.store.update_rollout, newest["id"], settled_at=iso(now))
        except Exception as exc:  # noqa: BLE001 - checked again next window; a settled cluster starts nothing
            log.warning("rollout %s: settled_at not stored (%s)", newest["id"], exc.__class__.__name__)
            return None
        newest["settled_at"] = iso(now)
        log.info("aborted rollout %s settled: every node is on %s", newest["id"], to_version)
        return None

    def _recently_created(self, name: str, now: float) -> bool:
        created = self._created.get(name)
        return created is not None and now - created < CREATE_GRACE_SECONDS

    def _selector(self, monitor: Mapping[str, Any] | None) -> UpgradedSelector | None:
        """The watched monitor's upgraded selector; one that does not parse is ignored, with a
        warning once per monitor and selector (its name only: never the spec in a log)."""
        try:
            return cohort_selector(monitor)
        except ValueError:
            name = _name(monitor) or "?"
            cohorts = ((monitor or {}).get("spec") or {}).get("cohorts")
            mark = (name, fingerprint(cohorts if isinstance(cohorts, Mapping) else {}))
            if mark not in self._bad_selectors:
                self._bad_selectors.add(mark)
                log.warning(
                    "rollout monitor %s: spec.cohorts.upgradedSelector does not parse or is empty; "
                    "ignored (cohorts from kubelet versions only)",
                    name,
                )
            return None

    @staticmethod
    def _stored_target(row: Mapping[str, Any] | None, selector: UpgradedSelector | None) -> str | None:
        """The stored `to_version` to pass back as the target. With a selector, one the stored
        `from_version` is already on is the observed versions of a rollout without a target, not a
        target (data-formats §5, "Versions"), so a later version change can still become one."""
        to_version = (row or {}).get("to_version") or None
        if (
            to_version
            and selector is not None
            and version_matches(str((row or {}).get("from_version") or ""), str(to_version))
        ):
            return None
        return to_version

    @classmethod
    def _stored_spec(cls, row: Mapping[str, Any], selector: UpgradedSelector | None = None) -> RolloutSpec:
        """An auto-detected rollout (or one whose monitor the cache lacks) keeps its stored start,
        versions and id, so a restart or a new leader rebuilds the same context. `selector`: the
        monitor's, when the cache has it (someone may add one to a monitor core created)."""
        started = epoch(row["started_at"])
        return RolloutSpec(
            name=row["cr_name"] or row["id"],
            created_at=started,
            from_version=row["from_version"] or None,
            to_version=cls._stored_target(row, selector),
            rollout_id=row["id"],
            started_at=started,
            upgraded_selector=selector,
        )

    @classmethod
    def _monitor_spec(
        cls,
        monitor: Mapping[str, Any],
        row: Mapping[str, Any] | None,
        now: float,
        selector: UpgradedSelector | None = None,
    ) -> RolloutSpec:
        """A monitor someone created: its own versions as written, else what was derived before.
        Its id: the stored rollout's, else the one its status records, else from its name and uid
        (never from the spec's content, so the selector does not change it)."""
        spec = monitor.get("spec") or {}
        status = monitor.get("status") or {}
        name = _name(monitor) or "rollout"
        created = creation_time(monitor)
        stored_id = status.get("rolloutId") if isinstance(status.get("rolloutId"), str) else None
        return RolloutSpec(
            name=name,
            created_at=created if created is not None else now,
            from_version=_spec_version(spec.get("fromVersion")) or ((row or {}).get("from_version") or None),
            to_version=_spec_version(spec.get("toVersion")) or cls._stored_target(row, selector),
            rollout_id=row["id"] if row is not None else (stored_id or None),
            started_at=epoch(row["started_at"]) if row is not None else None,
            uid=_uid(monitor),
            upgraded_selector=selector,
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
        history = self.history.timeline()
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
        if ctx is None or ctx.ended_at is not None or plan.stored(ctx):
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
        await asyncio.to_thread(self.store.save_rollout, values, steps, recommendation)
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

    async def record_late(
        self, ctx: RolloutContext, recommendation: Mapping[str, Any], hysteresis: Mapping[str, Any] | None
    ) -> bool:
        """A late window's recommendation (data-formats §5 "Late windows"): its row at the window's
        `ts` and the hysteresis after it. Phase, steps, status, SSE and metrics are left to the
        current window's `apply`, which announces the net change once. False when the rollout was
        never stored (nothing to attach the row to)."""
        if await asyncio.to_thread(self.store.get_rollout_row, ctx.rollout_id) is None:
            return False
        values: dict[str, Any] = {"id": ctx.rollout_id}
        if hysteresis is not None:
            values["hysteresis"] = dict(hysteresis)
        await asyncio.to_thread(self.store.save_rollout, values, (), recommendation)
        self._restored.add(ctx.rollout_id)  # this term's recommender holds the state now
        return True

    async def _create_monitor(self, ctx: RolloutContext, now: float) -> str | None:
        """Create the RolloutMonitor of an auto-detected rollout; its name and uid are then stored.

        A taken name (409) is adopted only when the object is core's own for this rollout (crds.md,
        "Name taken"); else the 8-digit name is tried once, and then the rollout stays in the store
        only for the rest of this process."""
        if not self.cache.has_resource(ROLLOUT_MONITORS.name):
            if not self._warned_no_crd:
                log.info("the RolloutMonitor CRD is not installed: rollouts are tracked in the store only")
                self._warned_no_crd = True
            return None
        if ctx.rollout_id in self._unnamed:
            return None
        for name in (monitor_name(ctx), monitor_name(ctx, digits=8)):
            outcome, uid = await self._post_or_adopt(name, ctx)
            if outcome == "failed":
                return None  # retried next window
            if outcome == "taken":
                continue
            self._created[name] = now
            await asyncio.to_thread(self.store.update_rollout, ctx.rollout_id, cr_name=name, cr_uid=uid)
            verb = "created" if outcome == "created" else "adopted its existing"
            log.info("rollout %s detected: %s RolloutMonitor %s", ctx.rollout_id, verb, name)
            return name
        self._unnamed.add(ctx.rollout_id)
        log.warning(
            "rollout %s: both RolloutMonitor names are taken by other objects; tracked in the store only",
            ctx.rollout_id,
        )
        return None

    async def _post_or_adopt(self, name: str, ctx: RolloutContext) -> tuple[str, str | None]:
        """("created" | "adopted", uid), ("taken", None) or ("failed", None)."""
        try:
            created = await asyncio.to_thread(
                self.kube.request,
                "POST",
                ROLLOUT_MONITORS.path(),
                body=monitor_body(name, ctx),
                timeout=PATCH_TIMEOUT,
            )
            return "created", _uid(created) if isinstance(created, Mapping) else None
        except KubeApiError as exc:
            if exc.status != 409:
                log.warning("creating rollout monitor %s failed (%s); retried next window", name, exc.status)
                return "failed", None
        except Exception as exc:  # noqa: BLE001 - the window goes on; the next one retries
            log.warning("creating rollout monitor %s failed (%s)", name, exc.__class__.__name__)
            return "failed", None
        try:
            existing = await asyncio.to_thread(
                self.kube.request, "GET", ROLLOUT_MONITORS.path(name=name), timeout=PATCH_TIMEOUT
            )
        except KubeApiError as exc:
            log.warning("reading rollout monitor %s failed (%s); retried next window", name, exc.status)
            return "failed", None
        except Exception as exc:  # noqa: BLE001 - the window goes on; the next one retries
            log.warning("reading rollout monitor %s failed (%s)", name, exc.__class__.__name__)
            return "failed", None
        existing = existing if isinstance(existing, Mapping) else None
        recorded = ((existing or {}).get("status") or {}).get("rolloutId")
        uid = _uid(existing)
        deleting = bool(((existing or {}).get("metadata") or {}).get("deletionTimestamp"))
        if _managed(existing) and uid is not None and recorded in (None, "", ctx.rollout_id) and not deleting:
            return "adopted", uid
        return "taken", None  # someone else's, another rollout's, or on its way out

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
