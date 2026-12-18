"""Rollout context (data-formats §5, "Rollout evaluation"): kind, steps, cohorts, start and end.

`build_rollout_context(history, ...)` is a pure function of what core observed: node-list snapshots
over time (`NodeListSnapshot`: kubelet version, `spec.unschedulable`, readiness, the `NodeReport`
upgrade window, static-pod images from `NodeFacts`), an optional RolloutMonitor (`RolloutSpec`) and
optional explicit step events (`StepEvent`: Tier 2 `step_*` events, fault-equivalent replays). It
returns the latest rollout in the history, ongoing or ended, or None. Rebuilding from a longer
history keeps the rollout id and the ids of the steps already seen.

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
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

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


@dataclass(frozen=True)
class NodeState:
    """One node as core saw it. `ready` and `upgrade_window` are None when unknown.

    `static_pod_images` are (component, image) pairs from the node's NodeFacts (control-plane nodes);
    empty means unknown, so a missing list is never read as a change.
    """

    name: str
    kubelet_version: str
    unschedulable: bool = False
    ready: bool | None = None
    control_plane: bool = False
    upgrade_window: bool | None = None
    upgrade_reasons: tuple[str, ...] = ()
    static_pod_images: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NodeListSnapshot:
    """Every node at `ts` (POSIX seconds). Record one whenever a node changes (informer event time)."""

    ts: float
    nodes: tuple[NodeState, ...]


@dataclass(frozen=True)
class RolloutSpec:
    """An explicit RolloutMonitor. `rollout_id` pins the id (the CR's `status.rolloutId`)."""

    name: str
    created_at: float
    from_version: str | None = None
    to_version: str | None = None
    rollout_id: str | None = None
    started_at: float | None = None
    kind: RolloutKind | None = None


@dataclass(frozen=True)
class StepEvent:
    """An explicit step (Tier 2 `step_*` events, fault-equivalent replays); `ts_end` None = open."""

    kind: StepKind
    node: str
    ts_start: float
    ts_end: float | None = None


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


def _identities(snapshot: NodeListSnapshot) -> dict[str, str]:
    out = {}
    for state in snapshot.nodes:
        identity = version_identity(state.kubelet_version)
        if identity:
            out[state.name] = identity
    return out


def _most_common(identities: Iterable[str]) -> str:
    counts = Counter(identities)
    if not counts:
        return ""
    return min(counts, key=lambda v: (-counts[v], _version_key(v)))


def _static_tags(state: NodeState) -> dict[str, str]:
    return {
        component: version_identity(image_tag(image))
        for component, image in state.static_pod_images
        if component in KUBERNETES_COMPONENTS and image_tag(image)
    }


def _by_name(snapshot: NodeListSnapshot) -> dict[str, NodeState]:
    return {state.name: state for state in snapshot.nodes}


def _find_trigger(snapshots: Sequence[NodeListSnapshot], first: int) -> _Trigger | None:
    """The first rollout start at or after snapshot index `first` (compared with the one before)."""
    for k in range(max(first, 1), len(snapshots)):
        prev, cur = snapshots[k - 1], snapshots[k]
        before, after = _identities(prev), _identities(cur)
        present = _by_name(prev)
        highest = max((version_precedence(v) for v in before.values()), default=None)
        candidates: list[str] = []
        movers: list[str] = []
        for name, identity in after.items():
            if name in before and before[name] != identity:
                candidates.append(identity)
                movers.append(name)
            elif name not in present and highest is not None and version_precedence(identity) > highest:
                candidates.append(identity)  # a surge node on a newer version
        current = _by_name(cur)
        for name, state in current.items():
            old = present.get(name)
            if old is None or not state.control_plane:
                continue
            old_tags, new_tags = _static_tags(old), _static_tags(state)
            for component, tag in new_tags.items():
                if component in old_tags and old_tags[component] != tag and parse_version(tag) is not None:
                    candidates.append(tag)
                    movers.append(name)
        from_identity = _most_common(before.values())
        if not candidates:
            continue
        to_identity = max(candidates, key=_version_key)
        if to_identity == from_identity:
            continue
        started = cur.ts
        for name in sorted(set(movers)):
            started = min(started, _retro_start(snapshots, k, name))
        return _Trigger(k, started, from_identity, to_identity)
    return None


def _retro_start(snapshots: Sequence[NodeListSnapshot], k: int, name: str) -> float:
    """When `name` became cordoned or NotReady without a break before snapshot k (else snapshot k)."""
    started = snapshots[k].ts
    for j in range(k - 1, -1, -1):
        state = _by_name(snapshots[j]).get(name)
        if state is None or not (state.unschedulable or state.ready is False):
            break
        if snapshots[k].ts - snapshots[j].ts > MAX_RETRO_SECONDS:
            break
        started = snapshots[j].ts
    return started


# ---------------------------------------------------------------- end


def _settled(snapshot: NodeListSnapshot, to_version: str) -> bool:
    return bool(snapshot.nodes) and all(
        version_matches(n.kubelet_version, to_version)
        and not n.unschedulable
        and n.ready is not False
        and n.upgrade_window is not True
        for n in snapshot.nodes
    )


def _find_end(
    snapshots: Sequence[NodeListSnapshot], start: int, to_version: str, now: float, grace: float
) -> tuple[float | None, int]:
    """(ended_at, index of the first snapshot after the rollout) or (None, len) while it goes on."""
    if not to_version:
        return None, len(snapshots)
    done: float | None = None
    for k in range(start, len(snapshots)):
        ts = snapshots[k].ts
        if done is not None and ts >= done + grace:
            return done + grace, k
        if not _settled(snapshots[k], to_version):
            done = None  # a change inside the grace period starts the wait again
        elif done is None:
            done = ts
    if done is not None and now >= done + grace:
        return done + grace, len(snapshots)
    return None, len(snapshots)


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
            self.upgrading = self._open("node_upgrade", ts)
        if self.draining is not None:
            self.draining.end = max(ts, self.draining.start)
            self.draining = None

    def upgrade_end(self, ts: float) -> None:
        if self.upgrading is not None:
            self.upgrading.end = ts
            self.upgrading = None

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


def _derive_steps(snapshots: Sequence[NodeListSnapshot], start: float, end: float) -> list[_Step]:
    reference = None
    for snapshot in snapshots:
        if snapshot.ts < start:
            reference = snapshot
    inside = [s for s in snapshots if start <= s.ts <= end]
    names = sorted({n.name for s in ([reference] if reference else []) + inside for n in s.nodes})
    steps: list[_Step] = []
    for name in names:
        machine = _NodeSteps(name)
        prev = _by_name(reference).get(name) if reference is not None else None
        known = reference is not None  # absence in the reference means "not a node yet"
        notready_since: float | None = None
        for snapshot in inside:
            ts = snapshot.ts
            cur = _by_name(snapshot).get(name)
            if cur is None:
                if prev is not None:
                    machine.removed(ts)
                prev, known, notready_since = None, True, None
                continue
            if prev is None:
                if known:
                    machine.joined(ts, cur.ready)
                prev, known = cur, True
                notready_since = ts if cur.ready is False else None
                continue
            old_tags, new_tags = dict(prev.static_pod_images), dict(cur.static_pod_images)
            if cur.control_plane and any(
                c in old_tags and old_tags[c] != image for c, image in new_tags.items()
            ):
                machine.static_change(ts)
            if cur.unschedulable and not prev.unschedulable:
                machine.cordon(ts)
            if cur.ready is False and prev.ready is not False:
                notready_since = ts
                if cur.unschedulable:
                    machine.upgrade_start(ts)
            old_version = version_identity(prev.kubelet_version)
            new_version = version_identity(cur.kubelet_version)
            if old_version and new_version and old_version != new_version:
                ongoing = prev.ready is False and notready_since is not None
                machine.upgrade_start(notready_since if ongoing and notready_since is not None else ts)
                if cur.ready is not False:
                    machine.upgrade_end(ts)
            if prev.ready is False and cur.ready is not False:
                machine.ready(ts)
                notready_since = None
            if prev.unschedulable and not cur.unschedulable:
                machine.uncordon(ts)
            prev = cur
        steps.extend(machine.out)
    return steps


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
    if spec is not None and spec.rollout_id:
        return spec.rollout_id
    seed = f"spec\x00{spec.name}" if spec is not None else f"auto\x00{iso(started_at)}"
    return f"r_{hashlib.sha256(seed.encode()).hexdigest()[:12]}"


def build_rollout_context(
    history: Iterable[NodeListSnapshot],
    *,
    spec: RolloutSpec | None = None,
    step_events: Iterable[StepEvent] = (),
    cluster_api: bool = False,
    now: float | None = None,
    params: RolloutParams | None = None,
) -> RolloutContext | None:
    """The latest rollout in `history` (ongoing or ended), or None (module docstring for the rules).

    `now` (POSIX seconds) defaults to the newest snapshot; snapshots after it are ignored.
    `cluster_api` is True when the Cluster API CRDs are present.
    """
    params = params or RolloutParams()
    snapshots = sorted(history, key=lambda s: s.ts)
    if now is None:
        now = snapshots[-1].ts if snapshots else (spec.created_at if spec is not None else None)
    if now is None:
        return None
    snapshots = [s for s in snapshots if s.ts <= now]
    events = sorted(
        (e for e in step_events if e.ts_start <= now),
        key=lambda e: (e.ts_start, e.kind, e.node),
    )

    if spec is not None:
        started_at = spec.started_at if spec.started_at is not None else spec.created_at
        first = next((k for k, s in enumerate(snapshots) if s.ts > started_at), len(snapshots))
        trigger = _find_trigger(snapshots, first)
        at_start = [s for s in snapshots if s.ts <= started_at]
        base = at_start[-1] if at_start else (snapshots[0] if snapshots else None)
        from_id = (
            trigger.from_identity
            if trigger is not None
            else _most_common(_identities(base).values())
            if base is not None
            else ""
        )
        to_id = version_identity(spec.to_version) or (trigger.to_identity if trigger is not None else "")
        from_display, to_display = _display(from_id, to_id) if to_id else (from_id, "")
        from_version = spec.from_version or from_display
        to_version = spec.to_version or to_display
        start_index = next((k for k, s in enumerate(snapshots) if s.ts >= started_at), len(snapshots))
        ended_at, _ = _find_end(snapshots, start_index, to_version, now, params.end_grace_seconds)
    else:
        found: tuple[_Trigger, float | None] | None = None
        search = 1
        while True:
            trigger = _find_trigger(snapshots, search)
            if trigger is None:
                break
            from_version, to_version = _display(trigger.from_identity, trigger.to_identity)
            ended_at, search = _find_end(snapshots, trigger.index, to_version, now, params.end_grace_seconds)
            found = (trigger, ended_at)
            if ended_at is None or search >= len(snapshots):
                break
        if found is None:
            return None
        trigger, ended_at = found
        started_at = trigger.started_at
        from_version, to_version = _display(trigger.from_identity, trigger.to_identity)

    end = epoch(iso(ended_at)) if ended_at is not None else now
    derived = _derive_steps(snapshots, started_at, end)
    explicit = [_Step(e.kind, e.node, e.ts_start, e.ts_end) for e in events if e.ts_start <= end]
    steps = _to_steps([*derived, *explicit])

    latest = snapshots[-1] if snapshots else None
    current = sorted(n.name for n in latest.nodes) if latest is not None else []
    versions = {n.name: n.kubelet_version for n in latest.nodes} if latest is not None else {}
    replayed = {
        e.node
        for e in events
        if e.kind in ("node_upgrade", "node_replace") and e.ts_end is not None and e.ts_end <= now
    }
    upgraded = [n for n in current if version_matches(versions[n], to_version) or n in replayed]
    upgraded += sorted(replayed - set(current)) if latest is None else []
    pending = [n for n in current if n not in upgraded]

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
