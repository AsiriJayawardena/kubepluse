"""Rollout context (data-formats §5, "Rollout evaluation"): kind, steps, cohorts, start and end.

`build_rollout_context(history, ...)` is a pure function of what core observed: node-list snapshots
over time (`NodeListSnapshot`: kubelet version, `spec.unschedulable`, readiness, the `NodeReport`
upgrade window, static-pod images from `NodeFacts`), an optional RolloutMonitor (`RolloutSpec`) and
optional explicit step events (`StepEvent`: Tier 2 `step_*` events, fault-equivalent replays). It
returns the latest rollout in the history, ongoing or ended, or None. Rebuilding from a longer
history keeps the rollout id and the ids of the steps already seen.

The history may also be given as a `NodeTimeline`: a baseline plus the changes after it, the form
core's node history keeps (`service/rollouts.py`). Every rule below reads only the nodes that change
from one snapshot to the next, so a build costs O(nodes + changes), never O(snapshots x nodes); a
snapshot list is converted to a timeline first. The result is the same for both forms.

**Start.** Without a spec, a rollout starts at the first snapshot where a node's kubelet version
changes, a node joins on a version newer than every node before it, or a control-plane node's
Kubernetes static-pod image changes. When the node that changed had been cordoned or NotReady just
before (for at most `MAX_RETRO_SECONDS`), the rollout starts where that began. History that starts
diverged starts nothing on its own. With a spec, the rollout starts at `spec.started_at` (default
`spec.created_at`).

**Steps** (per node, from consecutive snapshots inside the rollout):
- `cp_upgrade`: static-pod image changes on a control-plane node; changes at most
  `CP_BURST_SECONDS` apart extend one step.
- `node_cordon`: from the cordon to the uncordon (open while cordoned).
- `node_drain`: from the cordon until the upgrade starts or the node is uncordoned. Node lists do
  not show when evictions begin, so it starts with the cordon.
- `node_upgrade`: from the first NotReady sample while cordoned, or the version change, until the
  node is Ready again. A version change after an uncordoned NotReady run starts at that run.
- `node_uncordon`: the uncordon (an instant).
- `node_replace`: a node that joined during the rollout (until it is Ready) or left it (an instant).

**Cohorts:** `upgraded` = current nodes on `to_version` plus nodes whose explicit `node_upgrade` or
`node_replace` event has ended (fault-equivalent replays, where versions do not change); `pending` =
the other current nodes.

**Kind:** `cluster-api` when its CRDs are present; `kubeadm` when a `cp_upgrade` comes before any
step on another node; `managed-nodepool` when nodes are replaced; else `manual`.

**End:** the first snapshot from which every node is on `to_version`, schedulable, not NotReady and
without an open upgrade window, held for `end_grace_seconds`. `ended_at` is that snapshot's time plus
the grace period.

**Upgraded selector** (`RolloutSpec.upgraded_selector`, a RolloutMonitor's
`spec.cohorts.upgradedSelector`; crds.md "Cohorts from node labels"). Matched against each node's
`NodeState.labels` (only the keys selectors name). With one:
- cohorts: `upgraded` also holds the current nodes that match (the union with the version rule);
- steps: a node that starts matching gets a `node_upgrade` as if its version changed then, ending at
  the match (or at Ready); its last `node_upgrade` inside the cordon it is still in is extended
  instead of a second one opening;
- versions: without a target (no `spec.to_version`, no version change since the start) `to_version`
  equals `from_version` (both as observed), and the version rule is off whenever `from_version` is on
  `to_version`;
- end: every node matches instead of being on `to_version`.
Without one, every rule above is unchanged.
"""

from __future__ import annotations

import hashlib
import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from kubepulse.graph.selectors import LabelSelector, SelectorError, label_selector_from_dict
from kubepulse.runtime.frame import iso
from kubepulse.runtime.types import Mode, RolloutContext, RolloutKind, RolloutStep, StepKind

if TYPE_CHECKING:
    from kubepulse.service.settings import RolloutConfig

STEP_ORDER: Final[tuple[StepKind, ...]] = (
    "cp_upgrade",
    "node_cordon",
    "node_drain",
    "node_upgrade",
    "node_uncordon",
    "node_replace",
)
UPGRADE_STEPS: Final = frozenset({"cp_upgrade", "node_upgrade", "node_replace"})
KUBERNETES_COMPONENTS: Final = frozenset({"kube-apiserver", "kube-controller-manager", "kube-scheduler"})
CP_BURST_SECONDS: Final = 600.0
MAX_RETRO_SECONDS: Final = 3600.0
DEFAULT_WEIGHTS: Final[Mapping[str, float]] = {"step": 1.0, "cohort": 1.0, "baseline": 0.75}


# ---------------------------------------------------------------- inputs


@dataclass(frozen=True, slots=True)
class NodeState:
    """One node as core saw it. `ready` and `upgrade_window` are None when unknown.

    `static_pod_images` are (component, image) pairs from the node's NodeFacts (control-plane nodes);
    empty means unknown, so a missing list is never read as a change. `labels` are the (key, value)
    pairs, sorted, of the label keys some RolloutMonitor's upgraded selector names, never all the
    node's labels (data-formats §5, "Core's node history"); empty without such a selector. Slotted:
    the node history keeps one per change.
    """

    name: str
    kubelet_version: str
    unschedulable: bool = False
    ready: bool | None = None
    control_plane: bool = False
    upgrade_window: bool | None = None
    upgrade_reasons: tuple[str, ...] = ()
    static_pod_images: tuple[tuple[str, str], ...] = ()
    labels: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NodeListSnapshot:
    """Every node at `ts` (POSIX seconds). Record one whenever a node changes (informer event time)."""

    ts: float
    nodes: tuple[NodeState, ...]


@dataclass(frozen=True)
class RolloutSpec:
    """An explicit RolloutMonitor. `rollout_id` pins the id (the CR's `status.rolloutId`); without
    it the id comes from `name` and `uid` (the object's `metadata.uid`; `created_at` without one),
    never from the spec's content, so `upgraded_selector` (`spec.cohorts.upgradedSelector`, parsed by
    `upgraded_selector`) does not change it."""

    name: str
    created_at: float
    from_version: str | None = None
    to_version: str | None = None
    rollout_id: str | None = None
    started_at: float | None = None
    kind: RolloutKind | None = None
    uid: str | None = None
    upgraded_selector: LabelSelector | None = None


UpgradedSelector = LabelSelector  # the parsed `spec.cohorts.upgradedSelector` (graph/selectors.py)


def upgraded_selector(raw: Any) -> LabelSelector | None:
    """A RolloutMonitor's `spec.cohorts.upgradedSelector` (crds.md "Cohorts from node labels"):
    None when absent. Raises `SelectorError` (a ValueError) when it does not parse, and when it is
    empty: an empty label selector matches every node, which the CRD schema rejects."""
    if raw is None:
        return None
    try:
        selector = label_selector_from_dict(raw)
    except (TypeError, AttributeError) as exc:  # e.g. a matchExpressions that is not a list
        raise SelectorError("the upgraded selector is malformed") from exc
    if not selector.requirements:
        raise SelectorError("an empty upgraded selector would match every node")
    return selector


class _Selection:
    """Does a node match the upgraded selector? Memoised per label tuple: the tracked keys take few
    distinct values, so a build matches each combination once."""

    def __init__(self, selector: LabelSelector) -> None:
        self.selector = selector
        self._memo: dict[tuple[tuple[str, str], ...], bool] = {}

    def __call__(self, state: NodeState | None) -> bool:
        if state is None:
            return False
        labels = state.labels
        hit = self._memo.get(labels)
        if hit is None:
            hit = self._memo[labels] = self.selector.matches(dict(labels))
        return hit


@dataclass(frozen=True)
class StepEvent:
    """An explicit step (Tier 2 `step_*` events, fault-equivalent replays); `ts_end` None = open."""

    kind: StepKind
    node: str
    ts_start: float
    ts_end: float | None = None


Change = tuple[str, NodeState | None]  # a node and its new state; None: it left
Frame = tuple[float, tuple[Change, ...]]  # (time, the nodes that changed then); () changes nothing


@dataclass(frozen=True)
class NodeTimeline:
    """A node history as a baseline and the changes after it (data-formats §5, "Core's node history").

    `base` is every node at `base_ts`; `frames` follow in time order (never before `base_ts`), each
    the nodes that changed at its time. It stands for the snapshot list whose snapshot 0 is the
    base and whose snapshot k is frame k-1 applied to snapshot k-1, but its size grows with the
    number of changes, not with changes x nodes.
    """

    base_ts: float
    base: Mapping[str, NodeState]
    frames: Sequence[Frame] = ()

    @classmethod
    def of(cls, snapshots: Iterable[NodeListSnapshot]) -> NodeTimeline | None:
        """The timeline of a snapshot list (ordered by time, ties kept in order); None if empty."""
        ordered = sorted(snapshots, key=lambda s: s.ts)
        if not ordered:
            return None
        base = prev = _by_name(ordered[0])
        frames: list[Frame] = []
        for snapshot in ordered[1:]:
            cur = _by_name(snapshot)
            changes = tuple(
                (name, cur.get(name))
                for name in sorted(prev.keys() | cur.keys())
                if prev.get(name) != cur.get(name)
            )
            frames.append((snapshot.ts, changes))
            prev = cur
        return cls(ordered[0].ts, base, tuple(frames))

    @property
    def last_ts(self) -> float:
        return self.frames[-1][0] if self.frames else self.base_ts

    def stamps(self) -> list[float]:
        """The time of each snapshot it stands for."""
        return [self.base_ts, *(ts for ts, _ in self.frames)]

    def until(self, now: float) -> NodeTimeline | None:
        """Only what was seen at or before `now`; None when the base is later."""
        if self.base_ts > now:
            return None
        if self.last_ts <= now:
            return self
        cut = bisect_right([ts for ts, _ in self.frames], now)
        return replace(self, frames=tuple(self.frames[:cut]))

    def state_at(self, k: int) -> dict[str, NodeState]:
        """Every node at snapshot `k` (0 = the base)."""
        state = dict(self.base)
        for _, changes in self.frames[:k]:
            _apply(state, changes)
        return state

    def snapshots(self) -> list[NodeListSnapshot]:
        """The snapshot list it stands for, nodes by name (tests and debugging: O(changes x nodes))."""
        state = dict(self.base)
        out = [NodeListSnapshot(self.base_ts, tuple(state[k] for k in sorted(state)))]
        for ts, changes in self.frames:
            _apply(state, changes)
            out.append(NodeListSnapshot(ts, tuple(state[k] for k in sorted(state))))
        return out


def _apply(state: MutableMapping[str, NodeState], changes: Iterable[Change]) -> None:
    for name, new in changes:
        if new is None:
            state.pop(name, None)
        else:
            state[name] = new


@dataclass(frozen=True)
class RolloutParams:
    """`intelligence.runtime.rollout` (config.md) in seconds. Uncalibrated defaults until E2 freezes them."""

    window_seconds: int = 60
    end_grace_seconds: float = 600.0
    upgrade_grace_seconds: float = 180.0
    max_upgrade_mask_seconds: float = 600.0
    pre_windows: int = 30
    step_horizon_windows: int = 15
    cohort_post_windows: int = 5
    permutations: int = 1000
    alpha: float = 0.05
    weights: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))

    def weight(self, mode: Mode | str) -> float:
        return float(self.weights.get(mode, 0.0))

    @classmethod
    def from_config(cls, config: RolloutConfig, *, window_seconds: int) -> RolloutParams:
        return cls(
            window_seconds=window_seconds,
            end_grace_seconds=config.end_grace_minutes * 60.0,
            upgrade_grace_seconds=float(config.upgrade_grace_seconds),
            max_upgrade_mask_seconds=config.max_upgrade_mask_minutes * 60.0,
            pre_windows=config.pre_windows,
            step_horizon_windows=config.step_horizon_windows,
            cohort_post_windows=config.cohort_post_windows,
            permutations=config.permutations,
            alpha=config.alpha,
            weights={
                "step": config.weights.step,
                "cohort": config.weights.cohort,
                "baseline": config.weights.baseline,
            },
        )


# ---------------------------------------------------------------- versions


_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?(.*)$")


def version_identity(raw: str | None) -> str:
    """A kubelet version or image tag without the leading `v`: `v1.24.17-eks-1` -> `1.24.17-eks-1`."""
    text = (raw or "").strip()
    return text[1:] if text[:1] in ("v", "V") else text


def parse_version(identity: str) -> tuple[int, int, int, str] | None:
    match = _VERSION.match(identity)
    if match is None:
        return None
    return int(match[1]), int(match[2]), int(match[3] or 0), match[4]


def version_matches(raw: str, target: str) -> bool:
    """Is kubelet version `raw` on `target`? `1.24` matches every 1.24.x; `1.24.17` its builds."""
    identity, wanted = version_identity(raw), version_identity(target)
    if not identity or not wanted:
        return False
    if identity == wanted:
        return True
    return identity.startswith(wanted) and identity[len(wanted)] in ".-+"


def version_precedence(identity: str) -> tuple[Any, ...]:
    """A sort key in semantic-versioning precedence (data-formats §5, "Versions").

    Major, minor and patch numerically; a pre-release (`-rc.9`) before its release; pre-release
    identifiers dot by dot, numeric ones numerically and before alphanumeric ones, a shorter list
    first when the rest is equal. Build metadata (`+...`) does not count. Unparsable text sorts
    first. Equal keys are equal versions: `1.24.17+a` is not newer than `1.24.17+b`.
    """
    parsed = parse_version(identity)
    if parsed is None:
        return (0,)
    major, minor, patch, rest = parsed
    pre = rest.split("+", 1)[0]
    if pre.startswith("-"):
        pre = pre[1:]
    if not pre:
        return (1, major, minor, patch, 1, ())
    fields = tuple(
        (0, int(part), "") if part.isascii() and part.isdigit() else (1, 0, part) for part in pre.split(".")
    )
    return (1, major, minor, patch, 0, fields)


def _version_key(identity: str) -> tuple[tuple[Any, ...], str]:
    """`version_precedence`, then the text: a total order for picking one version deterministically."""
    return version_precedence(identity), identity


def _display(from_id: str, to_id: str) -> tuple[str, str]:
    """`major.minor` when the minors differ (the RolloutMonitor's form), else the full identities."""
    a, b = parse_version(from_id), parse_version(to_id)
    if a is not None and b is not None and a[:2] != b[:2]:
        return f"{a[0]}.{a[1]}", f"{b[0]}.{b[1]}"
    return from_id, to_id


def image_tag(image: str) -> str:
    """The tag of an image reference (`""` without one); a digest is ignored."""
    name = image.split("@", 1)[0].rsplit("/", 1)[-1]
    return name.rsplit(":", 1)[1] if ":" in name else ""


def epoch(stamp: str) -> float:
    """A §5 timestamp (`YYYY-MM-DDTHH:MM:SSZ`) as POSIX seconds."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


# ---------------------------------------------------------------- start


@dataclass(frozen=True)
class _Trigger:
    index: int
    started_at: float
    from_identity: str
    to_identity: str


def _identity(state: NodeState | None) -> str:
    return version_identity(state.kubelet_version) if state is not None else ""


def _id_counts(state: Mapping[str, NodeState]) -> Counter[str]:
    """How many nodes run each kubelet version identity (nodes without one are not counted)."""
    return Counter(i for i in map(_identity, state.values()) if i)


def _most_common(counts: Counter[str]) -> str:
    if not counts:
        return ""
    return min(counts, key=lambda v: (-counts[v], _version_key(v)))


def _held(state: NodeState) -> bool:
    """Cordoned or NotReady: the run a retro start reaches back through."""
    return state.unschedulable or state.ready is False


def _static_tags(state: NodeState) -> dict[str, str]:
    return {
        component: version_identity(image_tag(image))
        for component, image in state.static_pod_images
        if component in KUBERNETES_COMPONENTS and image_tag(image)
    }


def _by_name(snapshot: NodeListSnapshot) -> dict[str, NodeState]:
    return {state.name: state for state in snapshot.nodes}


def _find_trigger(timeline: NodeTimeline, stamps: Sequence[float], first: int) -> _Trigger | None:
    """The first rollout start at or after snapshot index `first` (compared with the one before).

    Only the nodes a frame changes can start a rollout, so each snapshot is compared with the one
    before through its changes; the version counts and each node's cordoned-or-NotReady run are
    kept as the frames are applied.
    """
    state = dict(timeline.base)
    counts = _id_counts(state)
    held_since = {name: 0 for name, s in state.items() if _held(s)}  # snapshot index the run began at
    begin = max(first, 1)
    for k, (_, changes) in enumerate(timeline.frames, start=1):
        if k >= begin:
            trigger = _trigger_at(k, changes, state, counts, held_since, stamps)
            if trigger is not None:
                return trigger
        for name, new in changes:
            old = state.get(name)
            old_id, new_id = _identity(old), _identity(new)
            if old_id:
                counts[old_id] -= 1
                if not counts[old_id]:
                    del counts[old_id]
            if new_id:
                counts[new_id] += 1
            if new is None:
                state.pop(name, None)
                held_since.pop(name, None)
                continue
            state[name] = new
            if _held(new):
                held_since.setdefault(name, k)
            else:
                held_since.pop(name, None)
    return None


def _trigger_at(
    k: int,
    changes: Sequence[Change],
    before: Mapping[str, NodeState],
    counts: Counter[str],
    held_since: Mapping[str, int],
    stamps: Sequence[float],
) -> _Trigger | None:
    """Does snapshot k (its `changes` against snapshot k-1, which is `before`) start a rollout?"""
    candidates: list[str] = []
    movers: list[str] = []
    for name, new in changes:
        if new is None:
            continue
        old = before.get(name)
        identity = _identity(new)
        if identity:
            if old is not None:
                if _identity(old) not in ("", identity):
                    candidates.append(identity)
                    movers.append(name)
            elif counts and version_precedence(identity) > max(map(version_precedence, counts)):
                candidates.append(identity)  # a surge node on a newer version
        if old is not None and new.control_plane:
            old_tags, new_tags = _static_tags(old), _static_tags(new)
            for component, tag in new_tags.items():
                if component in old_tags and old_tags[component] != tag and parse_version(tag) is not None:
                    candidates.append(tag)
                    movers.append(name)
    if not candidates:
        return None
    from_identity = _most_common(counts)
    to_identity = max(candidates, key=_version_key)
    if to_identity == from_identity:
        return None
    started = stamps[k]
    for name in sorted(set(movers)):
        started = min(started, _retro_start(stamps, k, held_since.get(name)))
    return _Trigger(k, started, from_identity, to_identity)


def _retro_start(stamps: Sequence[float], k: int, held_from: int | None) -> float:
    """When the mover became cordoned or NotReady without a break before snapshot k, at most
    `MAX_RETRO_SECONDS` earlier (else snapshot k). `held_from` is the snapshot its run began at."""
    if held_from is None:
        return stamps[k]
    j = max(held_from, bisect_left(stamps, stamps[k] - MAX_RETRO_SECONDS, 0, k))
    return stamps[j] if j < k else stamps[k]


# ---------------------------------------------------------------- end


def _find_end(
    timeline: NodeTimeline,
    stamps: Sequence[float],
    start: int,
    to_version: str,
    now: float,
    grace: float,
    *,
    selection: _Selection | None = None,
) -> tuple[float | None, int]:
    """(ended_at, index of the first snapshot after the rollout) or (None, len) while it goes on.

    A snapshot is settled when it has nodes and every one is on `to_version` (with `selection`: matches
    the upgraded selector instead), schedulable, not NotReady and without an open upgrade window; the
    count of unsettled nodes follows the frames.
    """
    n = len(stamps)
    if (not to_version and selection is None) or start >= n:
        return None, n
    matches: dict[str, bool] = {}

    def unsettled(node: NodeState) -> int:
        if selection is not None:
            ok = selection(node)
        else:
            known = matches.get(node.kubelet_version)
            if known is None:
                known = matches[node.kubelet_version] = version_matches(node.kubelet_version, to_version)
            ok = known
        settled = (
            ok and not node.unschedulable and node.ready is not False and node.upgrade_window is not True
        )
        return 0 if settled else 1

    state = timeline.state_at(start)
    waiting = sum(map(unsettled, state.values()))
    done: float | None = None
    for k in range(start, n):
        if k > start:
            for name, new in timeline.frames[k - 1][1]:
                old = state.get(name)
                if old is not None:
                    waiting -= unsettled(old)
                if new is None:
                    state.pop(name, None)
                else:
                    state[name] = new
                    waiting += unsettled(new)
        ts = stamps[k]
        if done is not None and ts >= done + grace:
            return done + grace, k
        if not state or waiting:
            done = None  # a change inside the grace period starts the wait again
        elif done is None:
            done = ts
    if done is not None and now >= done + grace:
        return done + grace, n
    return None, n


# ---------------------------------------------------------------- steps


@dataclass
class _Step:
    kind: StepKind
    node: str
    start: float
    end: float | None = None


class _NodeSteps:
    """The step state machine of one node (module docstring, "Steps")."""

    def __init__(self, node: str) -> None:
        self.node = node
        self.out: list[_Step] = []
        self.cordoned: _Step | None = None
        self.draining: _Step | None = None
        self.upgrading: _Step | None = None
        self.last_upgrade: _Step | None = None  # the latest node_upgrade, open or ended
        self.cp: _Step | None = None
        self.joining: _Step | None = None

    def _open(self, kind: StepKind, ts: float, end: float | None = None) -> _Step:
        step = _Step(kind, self.node, ts, end)
        self.out.append(step)
        return step

    def static_change(self, ts: float) -> None:
        if self.cp is not None and self.cp.end is not None and ts - self.cp.end <= CP_BURST_SECONDS:
            self.cp.end = ts
        else:
            self.cp = self._open("cp_upgrade", ts, ts)

    def cordon(self, ts: float) -> None:
        self.cordoned = self._open("node_cordon", ts)
        self.draining = self._open("node_drain", ts)

    def upgrade_start(self, ts: float) -> None:
        if self.upgrading is None:
            self.upgrading = self.last_upgrade = self._open("node_upgrade", ts)
        if self.draining is not None:
            self.draining.end = max(ts, self.draining.start)
            self.draining = None

    def upgrade_end(self, ts: float) -> None:
        if self.upgrading is not None:
            self.upgrading.end = ts
            self.upgrading = None

    def matched(self, ts: float, start: float, *, ready: bool | None) -> None:
        """The node started matching the upgraded selector at `ts`: like a version change (an
        upgrade from `start`, ending at `ts` unless the node is NotReady), except that a
        `node_upgrade` that already ended inside the cordon the node is still in, or at `ts`, is
        extended to `ts` instead of a second one opening."""
        last = self.last_upgrade
        if (
            self.upgrading is None
            and last is not None
            and last.end is not None
            and (last.end >= ts or (self.cordoned is not None and last.end >= self.cordoned.start))
        ):
            last.end = ts
            return
        self.upgrade_start(start)
        if ready is not False:
            self.upgrade_end(ts)

    def ready(self, ts: float) -> None:
        self.upgrade_end(ts)
        if self.joining is not None:
            self.joining.end = ts
            self.joining = None

    def uncordon(self, ts: float) -> None:
        for step in (self.cordoned, self.draining):
            if step is not None and step.end is None:
                step.end = ts
        self.cordoned = self.draining = None
        self._open("node_uncordon", ts, ts)

    def joined(self, ts: float, ready: bool | None) -> None:
        step = self._open("node_replace", ts, ts if ready is not False else None)
        self.joining = step if step.end is None else None

    def removed(self, ts: float) -> None:
        for step in (self.cordoned, self.draining, self.upgrading, self.joining):
            if step is not None and step.end is None:
                step.end = ts
        self.cordoned = self.draining = self.upgrading = self.joining = None
        self._open("node_replace", ts, ts)


def _derive_steps(
    timeline: NodeTimeline,
    stamps: Sequence[float],
    start: float,
    end: float,
    *,
    selection: _Selection | None = None,
) -> list[_Step]:
    """Every node's steps from the snapshots in [start, end], compared with the last one before
    `start` (the reference). Without a reference, the first snapshot inside is where each node's
    machine begins: a node there has not joined, and one absent there joins when it appears. With
    `selection`, a node that starts matching the upgraded selector gets its `node_upgrade`.

    A node's machine moves only when the node changes, so only the frames inside are walked, each
    for the nodes it changes.
    """
    reference = bisect_left(stamps, start) - 1  # the last snapshot before the start
    last = bisect_right(stamps, end) - 1  # the last snapshot inside
    if reference >= 0:
        prev = timeline.state_at(reference)
        notready: dict[str, float] = {}
        frames = timeline.frames[reference:last]  # snapshots reference+1 .. last
    elif last >= 0:  # the base itself is inside: every machine begins there
        prev = dict(timeline.base)
        notready = {name: timeline.base_ts for name, s in prev.items() if s.ready is False}
        frames = timeline.frames[:last]
    else:
        return []
    machines: dict[str, _NodeSteps] = {}
    for ts, changes in frames:
        for name, cur in changes:
            machine = machines.get(name)
            if machine is None:
                machine = machines[name] = _NodeSteps(name)
            _node_change(machine, prev, notready, name, cur, ts, selection)
    return [step for machine in machines.values() for step in machine.out]


def _node_change(
    machine: _NodeSteps,
    prev: dict[str, NodeState],
    notready: dict[str, float],
    name: str,
    cur: NodeState | None,
    ts: float,
    selection: _Selection | None = None,
) -> None:
    """One node's change at `ts` through its step machine (module docstring, "Steps"); `prev` and
    `notready` (since when the node is NotReady) are updated."""
    old = prev.get(name)
    if cur is None:
        if old is not None:
            machine.removed(ts)
        prev.pop(name, None)
        notready.pop(name, None)
        return
    prev[name] = cur
    if old is None:
        machine.joined(ts, cur.ready)
        if cur.ready is False:
            notready[name] = ts
        else:
            notready.pop(name, None)
        return
    old_tags, new_tags = dict(old.static_pod_images), dict(cur.static_pod_images)
    if cur.control_plane and any(c in old_tags and old_tags[c] != image for c, image in new_tags.items()):
        machine.static_change(ts)
    if cur.unschedulable and not old.unschedulable:
        machine.cordon(ts)
    if cur.ready is False and old.ready is not False:
        notready[name] = ts
        if cur.unschedulable:
            machine.upgrade_start(ts)
    old_version = version_identity(old.kubelet_version)
    new_version = version_identity(cur.kubelet_version)
    if old_version and new_version and old_version != new_version:
        since = notready.get(name)
        machine.upgrade_start(since if old.ready is False and since is not None else ts)
        if cur.ready is not False:
            machine.upgrade_end(ts)
    if selection is not None and not selection(old) and selection(cur):
        since = notready.get(name)
        machine.matched(ts, since if old.ready is False and since is not None else ts, ready=cur.ready)
    if old.ready is False and cur.ready is not False:
        machine.ready(ts)
        notready.pop(name, None)
    if old.unschedulable and not cur.unschedulable:
        machine.uncordon(ts)


def _step_id(kind: str, node: str, start: str) -> str:
    digest = hashlib.sha256("\x00".join((kind, node, start)).encode()).hexdigest()
    return f"s_{digest[:10]}"


def _to_steps(raw: Iterable[_Step]) -> tuple[RolloutStep, ...]:
    out: dict[tuple[str, str, str], RolloutStep] = {}
    for step in raw:
        start = iso(step.start)
        key = (step.kind, step.node, start)
        if key in out:
            continue
        out[key] = RolloutStep(
            id=_step_id(*key),
            kind=step.kind,
            node=step.node,
            ts_start=start,
            ts_end=iso(step.end) if step.end is not None else None,
        )
    order: dict[str, int] = {kind: i for i, kind in enumerate(STEP_ORDER)}
    return tuple(sorted(out.values(), key=lambda s: (s.ts_start, order.get(s.kind, 99), s.node)))


def _kind(steps: Sequence[RolloutStep], *, cluster_api: bool) -> RolloutKind:
    if cluster_api:
        return "cluster-api"
    cp_steps = [s for s in steps if s.kind == "cp_upgrade"]
    if cp_steps:
        first_cp = min(s.ts_start for s in cp_steps)
        cp_nodes = {s.node for s in cp_steps}
        if not any(s.ts_start < first_cp and s.node not in cp_nodes for s in steps):
            return "kubeadm"
    if any(s.kind == "node_replace" for s in steps):
        return "managed-nodepool"
    return "manual"


# ---------------------------------------------------------------- the builder


def _rollout_id(spec: RolloutSpec | None, started_at: float) -> str:
    """data-formats §5 `rollout_id`: the recorded id, else from the monitor's name and uid (its
    creation time without one), else from the start of an auto-detected rollout."""
    if spec is not None and spec.rollout_id:
        return spec.rollout_id
    if spec is None:
        seed = f"auto\x00{iso(started_at)}"
    else:
        seed = "\x00".join(("spec", spec.name, spec.uid or iso(spec.created_at)))
    return f"r_{hashlib.sha256(seed.encode()).hexdigest()[:12]}"


def build_rollout_context(
    history: Iterable[NodeListSnapshot] | NodeTimeline | None,
    *,
    spec: RolloutSpec | None = None,
    step_events: Iterable[StepEvent] = (),
    cluster_api: bool = False,
    now: float | None = None,
    params: RolloutParams | None = None,
) -> RolloutContext | None:
    """The latest rollout in `history` (ongoing or ended), or None (module docstring for the rules).

    `history` is a snapshot list or a `NodeTimeline` (the same result for both). `now` (POSIX
    seconds) defaults to the newest snapshot; snapshots after it are ignored. `cluster_api` is True
    when the Cluster API CRDs are present.
    """
    params = params or RolloutParams()
    timeline = history if isinstance(history, NodeTimeline) else NodeTimeline.of(history or ())
    if now is None:
        now = timeline.last_ts if timeline is not None else (spec.created_at if spec is not None else None)
    if now is None:
        return None
    timeline = timeline.until(now) if timeline is not None else None
    stamps = timeline.stamps() if timeline is not None else []
    events = sorted(
        (e for e in step_events if e.ts_start <= now),
        key=lambda e: (e.ts_start, e.kind, e.node),
    )
    selector = spec.upgraded_selector if spec is not None else None
    selection = _Selection(selector) if selector is not None else None
    by_version = True  # the version rule: a node on `to_version` is upgraded

    if spec is not None:
        started_at = spec.started_at if spec.started_at is not None else spec.created_at
        trigger = None
        from_id = ""
        ended_at: float | None = None
        if timeline is not None:
            trigger = _find_trigger(timeline, stamps, bisect_right(stamps, started_at))
            base = timeline.state_at(
                max(bisect_right(stamps, started_at) - 1, 0)
            )  # the start, else the first
            from_id = trigger.from_identity if trigger is not None else _most_common(_id_counts(base))
        to_id = version_identity(spec.to_version) or (trigger.to_identity if trigger is not None else "")
        from_display, to_display = _display(from_id, to_id) if to_id else (from_id, "")
        from_version = spec.from_version or from_display
        to_version = spec.to_version or to_display
        if selection is not None:
            # No target: the versions as observed, both equal. The version rule is off whenever the
            # source is already on the target (data-formats §5, "Versions", with a selector).
            to_version = to_version or from_version
            by_version = not version_matches(from_version, to_version)
        if timeline is not None:
            start_index = bisect_left(stamps, started_at)
            ended_at, _ = _find_end(
                timeline,
                stamps,
                start_index,
                to_version,
                now,
                params.end_grace_seconds,
                selection=selection,
            )
    else:
        if timeline is None:
            return None
        found: tuple[_Trigger, float | None] | None = None
        search = 1
        while True:
            trigger = _find_trigger(timeline, stamps, search)
            if trigger is None:
                break
            from_version, to_version = _display(trigger.from_identity, trigger.to_identity)
            ended_at, search = _find_end(
                timeline, stamps, trigger.index, to_version, now, params.end_grace_seconds
            )
            found = (trigger, ended_at)
            if ended_at is None or search >= len(stamps):
                break
        if found is None:
            return None
        trigger, ended_at = found
        started_at = trigger.started_at
        from_version, to_version = _display(trigger.from_identity, trigger.to_identity)

    end = epoch(iso(ended_at)) if ended_at is not None else now
    derived = (
        _derive_steps(timeline, stamps, started_at, end, selection=selection) if timeline is not None else []
    )
    explicit = [_Step(e.kind, e.node, e.ts_start, e.ts_end) for e in events if e.ts_start <= end]
    steps = _to_steps([*derived, *explicit])

    latest = timeline.state_at(len(timeline.frames)) if timeline is not None else {}
    current = sorted(latest)
    replayed = {
        e.node
        for e in events
        if e.kind in ("node_upgrade", "node_replace") and e.ts_end is not None and e.ts_end <= now
    }
    upgraded = [
        name
        for name in current
        if (by_version and version_matches(latest[name].kubelet_version, to_version))
        or (selection is not None and selection(latest[name]))
        or name in replayed
    ]
    upgraded += sorted(replayed - set(current)) if timeline is None else []
    on_target = set(upgraded)
    pending = [name for name in current if name not in on_target]

    kind = spec.kind if spec is not None and spec.kind is not None else _kind(steps, cluster_api=cluster_api)
    return RolloutContext(
        rollout_id=_rollout_id(spec, started_at),
        kind=kind,
        from_version=from_version,
        to_version=to_version,
        started_at=iso(started_at),
        ended_at=iso(ended_at) if ended_at is not None else None,
        steps=steps,
        cohorts={"upgraded": tuple(upgraded), "pending": tuple(pending)},
    )


# ---------------------------------------------------------------- spans used by masking and the modes


Span = tuple[float, float]


@dataclass(frozen=True)
class Spans:
    """When a rollout explains odd data, as closed intervals in POSIX seconds (data-formats §5).

    - `upgrade[node]`: the node is inside its own upgrade (`cp_upgrade`, `node_upgrade`,
      `node_replace`): `[start, min(end + upgrade_grace, start + max_upgrade_mask)]`; an open step
      masks until the cap. `node_ready` and `agent_silent` are masked there.
    - `silent_all`: `cp_upgrade` spans, during which `agent_silent` is masked on every node.
    - `churn[node]`: `[start, (end or the window end) + drain_grace]` over every step of the node
      (the churn grace, `masking.drain_grace_seconds`); `any_churn` masks every node's churn.
    - `settled[node]`: after this time the node's steps (plus grace) are over; cohort mode uses only
      later points.
    """

    upgrade: Mapping[str, tuple[Span, ...]]
    silent_all: tuple[Span, ...]
    churn: Mapping[str, tuple[Span, ...]]
    settled: Mapping[str, float]

    @property
    def any_churn(self) -> tuple[Span, ...]:
        return tuple(span for spans in self.churn.values() for span in spans)


def rollout_spans(ctx: RolloutContext, end: float, params: RolloutParams, *, drain_grace: float) -> Spans:
    upgrade: dict[str, list[Span]] = {}
    churn: dict[str, list[Span]] = {}
    settled: dict[str, float] = {}
    silent: list[Span] = []
    transition_grace = max(params.upgrade_grace_seconds, drain_grace)
    for step in ctx.steps:
        start = epoch(step.ts_start)
        if start > end:
            continue
        stop = epoch(step.ts_end) if step.ts_end is not None else None
        churn.setdefault(step.node, []).append((start, (stop if stop is not None else end) + drain_grace))
        settle = (stop if stop is not None else end) + transition_grace
        settled[step.node] = max(settled.get(step.node, -math.inf), settle)
        if step.kind in UPGRADE_STEPS:
            cap = start + params.max_upgrade_mask_seconds
            masked = (start, cap if stop is None else min(stop + params.upgrade_grace_seconds, cap))
            upgrade.setdefault(step.node, []).append(masked)
            if step.kind == "cp_upgrade":
                silent.append(masked)
    return Spans(
        upgrade={k: tuple(v) for k, v in upgrade.items()},
        silent_all=tuple(silent),
        churn={k: tuple(v) for k, v in churn.items()},
        settled=settled,
    )


def upgrade_step_of(ctx: RolloutContext, node: str, at: float) -> RolloutStep | None:
    """The node's latest upgrade step (`UPGRADE_STEPS`) started at or before `at`, else its latest step."""
    started = [s for s in ctx.steps if s.node == node and epoch(s.ts_start) <= at]
    upgrades = [s for s in started if s.kind in UPGRADE_STEPS]
    pool = upgrades or started
    return max(pool, key=lambda s: (s.ts_start, s.kind)) if pool else None


def with_window(params: RolloutParams, window_seconds: int) -> RolloutParams:
    return (
        params if params.window_seconds == window_seconds else replace(params, window_seconds=window_seconds)
    )
