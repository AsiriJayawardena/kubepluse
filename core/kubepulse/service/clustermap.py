"""The cluster map for `GET /map` (api.md "Map"): where things run, what reaches them, and what can hold up
an upgrade.

    built = build_map(MapInputs(cache=cache, now=now, findings=..., incidents=..., rollout=...))
    built.answer.body                        # the JSON of `GET /map`
    part_pods(cache, built, now=now, node="worker-1")
    group_nodes(built, "eu-1/fast")

`build_map` is pure: the same inputs give the same bytes. It states what the objects say and attaches the
stored findings and incidents by their object key; it never works out a cause. `MapService` builds the map
on request, one build at a time, and uses an answer again for a while.

Never in an answer: a Secret's name, an env value, a volume, an image, or what a container or a condition
says, because such a message can name a Secret. The one message is the scheduler's, scrubbed like the note
of an Event.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, Final

from kubepulse.graph.selectors import (
    IN,
    NOTHING,
    LabelSelector,
    SelectorError,
    label_selector_from_dict,
    label_selector_from_map,
)
from kubepulse.incidents.model import CLUSTER, format_time
from kubepulse.incidents.rules import PRESSURE_CONDITIONS
from kubepulse.incidents.signals import resolve_workload
from kubepulse.kb.loader import KnowledgeBase
from kubepulse.kb.model import severity_rank
from kubepulse.prechange.checks.pdb_blocks_drain import IntOrPercentError, allowed_disruptions
from kubepulse.prechange.checks.pods import (
    CONTROL_PLANE_LABELS,
    TERMINAL_PHASES,
    bypasses_pdb,
)
from kubepulse.prechange.checks.webhook_blocks_on_failure import (
    WEBHOOK_GROUP,
    WEBHOOK_KINDS,
    failure_policy,
    intercepting_rules,
)
from kubepulse.runtime.rollout import UPGRADE_STEPS
from kubepulse.service.cache import ClusterCache
from kubepulse.service.eventstore import scrub_note
from kubepulse.service.metrics import MAP_BUILD_SECONDS
from kubepulse.service.workloads import (
    GROUPS,
    controller_ref,
    is_top_level,
    key_of,
    pod_spec_of,
    replicas_of,
    status_of,
)
from kubepulse.snapshot.formats import api_group
from kubepulse.store.repo import Store

Obj = Mapping[str, Any]
Row = dict[str, Any]

# ---------------------------------------------------------------- words and limits (api.md "Map")

READY: Final = "ready"
STARTING: Final = "starting"
NOT_READY: Final = "not_ready"
FAILING: Final = "failing"
UNSCHEDULABLE: Final = "unschedulable"
BLOCKED: Final = "blocked"
LEAVING: Final = "leaving"
FINISHED: Final = "finished"
STATES: Final = (READY, STARTING, NOT_READY, FAILING, UNSCHEDULABLE, BLOCKED, LEAVING, FINISHED)
NEEDS_SOMEBODY: Final = frozenset({NOT_READY, FAILING, UNSCHEDULABLE, BLOCKED})
ON_ITS_WAY: Final = frozenset({STARTING, LEAVING})
ANSWERS: Final = frozenset({READY, BLOCKED})  # a blocked pod is Ready too

NOW: Final = "now"
NEXT_UPGRADE: Final = "next_upgrade"
ATTENTION_ORDER: Final = (NOW, NEXT_UPGRADE, None)

ALL_PODS_NODES: Final = 60  # the most nodes and pods of level `pods`
ALL_PODS: Final = 1500
ALL_NODES: Final = 500  # the most nodes of level `nodes`
MOST_NODES: Final = 200
MOST_GROUPS: Final = 200
MOST_PODS: Final = 300
MOST_APPS: Final = {True: 2000, False: 500}  # by "is this level `pods`?"
MOST_OTHERS: Final = {True: 500, False: 200}  # ways, guards and selections, each
MOST_REFS: Final = 3  # findings or incidents named on one part
MOST_PART_APPS: Final = 20  # apps named on one way or guard
MOST_HOSTS: Final = 5
MOST_SET_NODES: Final = 200  # names in one node set of a selection
MOST_MESSAGE: Final = 300

STARTS_FOR: Final = timedelta(minutes=5)
NORMAL_WAITS: Final = frozenset({"ContainerCreating", "PodInitializing"})
NO_NODE_FITS: Final = "Unschedulable"
GATED: Final = "SchedulingGated"  # held back on purpose, by whoever set the gate
SYSTEM_NAMESPACES: Final = frozenset({"kube-system", "kube-public", "kube-node-lease"})
CRITICAL_CLASSES: Final = frozenset({"system-cluster-critical", "system-node-critical"})
ABNORMAL: Final = frozenset({*PRESSURE_CONDITIONS, "NetworkUnavailable"})
ZONE_LABEL: Final = "topology.kubernetes.io/zone"
POOL_LABELS: Final = (
    "cloud.google.com/gke-nodepool",
    "eks.amazonaws.com/nodegroup",
    "kubernetes.azure.com/agentpool",
    "karpenter.sh/nodepool",
    "kops.k8s.io/instancegroup",
)
# Worst first.
APP_STATUS_ORDER: Final = (
    "failed",
    "degraded",
    "progressing",
    "unknown",
    "suspended",
    "scaled_down",
    "scheduled",
    "available",
)
WEBHOOK_ORDER: Final = ("down", "one_pod", "one_node", "unknown", "outside", "ok")
# The checks whose evidence holds the node sets before and after the upgrade.
NODE_SET_CHECKS: Final = frozenset({"selector_depends_on_label", "toleration_missing_for_taint"})

POD: Final = ("", "Pod")
NODE: Final = ("", "Node")
SERVICE: Final = ("", "Service")
INGRESS: Final = ("networking.k8s.io", "Ingress")
BUDGET: Final = ("policy", "PodDisruptionBudget")
READ: Final = (
    POD,
    NODE,
    SERVICE,
    INGRESS,
    BUDGET,
    *((WEBHOOK_GROUP, kind) for kind in sorted(WEBHOOK_KINDS)),
    *((group, kind) for kind, group in GROUPS.items()),
)

REUSE_MIN_S: Final = 2.0
REUSE_MAX_S: Final = 15.0
REUSE_BUILDS: Final = 10  # an answer is used for this many build times


# ---------------------------------------------------------------- inputs and result


@dataclass(frozen=True)
class Behind:
    """Since when the map shows the past: core cannot follow these `resources`, or, without any, the API
    server does not answer at all."""

    since: datetime
    resources: tuple[str, ...] = ()

    def row(self) -> Row:
        return {
            "since": format_time(self.since),
            "all": not self.resources,
            "resources": list(self.resources),
        }


@dataclass(frozen=True)
class MapInputs:
    """What the map is built from. `findings` are the open ones as `{id, kb_id, severity, object_key}`, with
    `field`, `target_version` and `evidence` for those that hold node sets; `incidents` the open ones as
    `{id, type, severity, entity_kind, entity_key}`; `rollout` the stored row of the watched rollout and
    `steps` its open steps as `{kind, node}`. `agent` gives a node's heartbeat state."""

    cache: ClusterCache
    now: datetime
    findings: Sequence[Obj] = ()
    incidents: Sequence[Obj] = ()
    rollout: Obj | None = None
    steps: Sequence[Obj] = ()
    agent: Callable[[str], str] = lambda _: "missing"
    own_namespaces: frozenset[str] = frozenset()
    behind: Behind | None = None


@dataclass(frozen=True)
class Answer:
    """The body of `GET /map` and its revision, a hash of everything in it but `generated_at`."""

    revision: str
    body: bytes

    @cached_property
    def compressed(self) -> bytes:
        return gzip.compress(self.body, compresslevel=5, mtime=0)


@dataclass(frozen=True)
class Holding:
    """A budget that holds pods on cordoned nodes."""

    key: str
    namespace: str
    selector: LabelSelector


@dataclass(frozen=True)
class Built:
    """An answer, and what `/map/nodes` and `/map/pods` need besides the cache."""

    answer: Answer
    nodes: tuple[Row, ...]  # every node, also those the answer only counts
    cordoned: frozenset[str]
    holding: tuple[Holding, ...]
    pods_as_of: datetime | None = None  # set while core cannot follow the pods


def read_inputs(
    cache: ClusterCache,
    store: Store,
    kb: KnowledgeBase,
    *,
    now: datetime,
    agent: Callable[[str], str],
    own_namespaces: frozenset[str],
    behind: Behind | None = None,
) -> MapInputs:
    """The inputs from the cache and the store (blocking)."""
    checks = [entry.id for entry in kb.entries if entry.check_kind in NODE_SET_CHECKS]
    with_sets = {f["id"]: f for f in store.open_findings_of(checks)}
    watched = store.list_rollouts(phases=("Watching",), limit=1).items
    rollout_id = str(watched[0]["id"]) if watched else None
    return MapInputs(
        cache=cache,
        now=now,
        findings=[with_sets.get(f["id"], f) for f in store.open_finding_refs()],
        incidents=store.open_incident_refs(),
        rollout=store.get_rollout_row(rollout_id) if rollout_id else None,
        steps=store.open_rollout_steps(rollout_id) if rollout_id else (),
        agent=agent,
        own_namespaces=own_namespaces,
        behind=behind,
    )


# ---------------------------------------------------------------- pods


class _Pod:
    """One pod with what the map says about it. Large clusters have 150,000, so it stays small."""

    __slots__ = ("app", "held_by", "name", "namespace", "node", "obj", "reason", "state")

    def __init__(self, obj: Obj, app: str, state: str, reason: str | None) -> None:
        metadata = obj["metadata"]
        self.obj = obj
        self.namespace: str = metadata.get("namespace") or ""
        self.name: str = metadata["name"]
        self.node: str | None = (obj.get("spec") or {}).get("nodeName") or None
        self.app = app
        self.state = state
        self.reason = reason
        self.held_by: str | None = None

    def held(self, budget: str) -> None:
        self.state, self.held_by = BLOCKED, self.held_by or budget

    def row(self) -> Row:
        status = self.obj.get("status") or {}
        message = None
        if self.state == UNSCHEDULABLE:
            message = scrub_note(str(_condition(status, "PodScheduled").get("message") or ""))[:MOST_MESSAGE]
        return {
            "namespace": self.namespace,
            "name": self.name,
            "app": self.app,
            "node": self.node,
            "state": self.state,
            "reason": self.reason,
            "message": message or None,
            "restarts": sum(int(c.get("restartCount") or 0) for c in _containers(status)),
            "blocked_by": self.held_by,
            "created_at": self.obj["metadata"].get("creationTimestamp"),
        }


def _containers(status: Obj) -> list[Obj]:
    return [*(status.get("initContainerStatuses") or ()), *(status.get("containerStatuses") or ())]


def _condition(status: Obj, kind: str) -> Obj:
    for condition in status.get("conditions") or ():
        if condition.get("type") == kind:
            return condition  # type: ignore[no-any-return]
    return {}


def _young_after(now: datetime) -> str:
    """A pod created after this moment is still starting. Timestamps of the API server sort as text."""
    return format_time(now - STARTS_FOR)


def pod_state(pod: Obj, young_after: str) -> tuple[str, str | None]:
    """The state and its reason, first match wins. `blocked` comes later: it depends on the budgets."""
    metadata, status = pod["metadata"], pod.get("status") or {}
    if status.get("phase") in TERMINAL_PHASES:
        return FINISHED, None
    if metadata.get("deletionTimestamp") is not None:
        return LEAVING, None
    waits: str | None = None
    for container in _containers(status):
        state = container.get("state") or {}
        if (waiting := state.get("waiting")) is not None:
            reason = waiting.get("reason")
            if reason and reason not in NORMAL_WAITS:
                return FAILING, str(reason)
            waits = waits or reason
        elif (ended := state.get("terminated")) is not None and ended.get("exitCode"):
            return FAILING, str(ended.get("reason") or "Error")
    ready = _condition(status, "Ready")
    if ready.get("status") == "True":
        return READY, None
    if not (pod.get("spec") or {}).get("nodeName"):
        scheduled = _condition(status, "PodScheduled")
        if scheduled.get("status") == "False" and scheduled.get("reason") == NO_NODE_FITS:
            return UNSCHEDULABLE, NO_NODE_FITS
        if scheduled.get("reason") == GATED:
            return STARTING, GATED
    reason = waits or ready.get("reason") or None
    return (STARTING if (metadata.get("creationTimestamp") or "") > young_after else NOT_READY), reason


class _Owners:
    """Which app a pod belongs to: the top of its controller chain, as incidents name their workload.
    Pods of one controller share the answer."""

    def __init__(self, cache: ClusterCache) -> None:
        self.names = {(r.group, r.kind): r.name for r in cache.resources()}
        self._cache = cache
        self._known: dict[tuple[Any, ...], str] = {}
        self.static: set[str] = set()

    def listed(self, kind: tuple[str, str]) -> bool:
        """False while core has no list of this kind: then "none found" says nothing."""
        name = self.names.get(kind)
        return name is None or self._cache.count(name) is not None

    def objects(self, kind: tuple[str, str]) -> list[Row]:
        name = self.names.get(kind)
        return self._cache.list_objects(name) if name is not None else []

    def lookup(self, key: str) -> Row | None:
        group, kind = key.split("/", 2)[:2]
        name = self.names.get((group, kind))
        return self._cache.get(name, key) if name is not None else None

    def of_pod(self, pod: Obj) -> str:
        metadata = pod["metadata"]
        namespace, name = metadata.get("namespace") or "", metadata["name"]
        ref = controller_ref(pod)
        if ref is None:
            return f"/Pod/{namespace}/{name}"
        owner = (namespace, ref.get("apiVersion"), ref.get("kind"), ref.get("name"))
        if owner[2] == "Node" and api_group(str(owner[1] or "")) == "":
            app = f"/Pod/{namespace}/{name.removesuffix(f'-{owner[3]}')}"
            self.static.add(app)
            return app
        found = self._known.get(owner)
        if found is None:
            found = self._known[owner] = resolve_workload(pod, self.lookup)
        return found

    def top_of(self, obj: Obj) -> str:
        """The same for any object: its own key without a controller."""
        return key_of(obj) if controller_ref(obj) is None else resolve_workload(obj, self.lookup)


# ---------------------------------------------------------------- selectors


class _SameLabels:
    __slots__ = ("labels", "pods")

    def __init__(self, labels: Mapping[str, str]) -> None:
        self.labels = labels
        self.pods: list[_Pod] = []


class _Selected:
    """Finds the pods a selector picks. Pods with the same labels are looked at once, and a selector with
    an equal pair looks only at those that have it."""

    def __init__(self, pods: Iterable[_Pod]) -> None:
        self._sets: dict[str, dict[tuple[tuple[str, str], ...], _SameLabels]] = defaultdict(dict)
        self._pairs: dict[tuple[str, str, str], list[_SameLabels]] = defaultdict(list)
        for pod in pods:
            labels = pod.obj["metadata"].get("labels") or {}
            of_namespace, key = self._sets[pod.namespace], tuple(labels.items())
            same = of_namespace.get(key)
            if same is None:
                same = of_namespace[key] = _SameLabels(labels)
                for name, value in labels.items():
                    self._pairs[pod.namespace, name, value].append(same)
            same.pods.append(pod)

    def __call__(self, namespace: str, selector: LabelSelector) -> list[_Pod]:
        if selector.nothing:
            return []
        candidates: Iterable[_SameLabels] = self._sets.get(namespace, {}).values()
        most = len(self._sets.get(namespace, {}))
        for wanted in selector.requirements:
            if wanted.operator == IN and len(wanted.values) == 1:
                with_pair = self._pairs.get((namespace, wanted.key, wanted.values[0]), [])
                if len(with_pair) < most:
                    candidates, most = with_pair, len(with_pair)
        return [pod for same in candidates if selector.matches(same.labels) for pod in same.pods]


# ---------------------------------------------------------------- the build


def build_map(inputs: MapInputs) -> Built:
    return _Builder(inputs).build()


class _Builder:
    def __init__(self, inputs: MapInputs) -> None:
        self.inputs = inputs
        self.owners = _Owners(inputs.cache)
        self.nodes: dict[str, Row] = {}
        self.apps: dict[str, Row] = {}
        self.ways: dict[str, Row] = {}
        self.guards: dict[str, Row] = {}
        self.whole_cluster: list[Row] = []  # incidents
        self.states: Counter[str] = Counter()
        self.finished_jobs = 0

    def build(self) -> Built:
        inputs, as_of = self.inputs, self._pods_as_of()
        young_after = _young_after(as_of or inputs.now)
        pods = []
        for obj in self.owners.objects(POD):
            state, reason = pod_state(obj, young_after)
            pods.append(_Pod(obj, self.owners.of_pod(obj), state, reason))
        self.alive = [p for p in pods if p.state != FINISHED]
        self.selected = _Selected(self.alive)

        self._add_nodes()
        cordoned = frozenset(n for n, row in self.nodes.items() if row["cordoned"])
        holding = self._add_budgets(cordoned)  # first: it decides which pods are blocked
        self._add_services()
        self._add_ingresses()
        self._add_webhooks()
        self._add_apps(pods)
        self._count(pods)
        selections, elsewhere = self._attach()
        self._judge()
        return Built(
            answer=self._answer(pods, selections, elsewhere),
            nodes=tuple(self.nodes[name] for name in sorted(self.nodes)),
            cordoned=cordoned,
            holding=holding,
            pods_as_of=as_of,
        )

    def _pods_as_of(self) -> datetime | None:
        behind = self.inputs.behind
        if behind is None or (behind.resources and self.owners.names.get(POD) not in behind.resources):
            return None
        return behind.since

    # ------------------------------------------------------------ nodes

    def _add_nodes(self) -> None:
        rollout = self.inputs.rollout
        cohorts = (rollout or {}).get("cohorts") or {}
        upgraded, pending = set(cohorts.get("upgraded") or ()), set(cohorts.get("pending") or ())
        upgrading = {s["node"] for s in self.inputs.steps if s["kind"] in UPGRADE_STEPS}

        def upgrade(name: str, cordoned: bool) -> str | None:
            if name in upgrading:
                return "upgrading"
            if name in upgraded:
                return "upgraded"
            if name in pending:
                return "draining" if cordoned else "waiting"
            return None

        for obj in self.owners.objects(NODE):
            name, status = str(obj["metadata"]["name"]), obj.get("status") or {}
            labels = obj["metadata"].get("labels") or {}
            cordoned = bool((obj.get("spec") or {}).get("unschedulable"))
            self.nodes[name] = {
                "name": name,
                "ready": _condition(status, "Ready").get("status") == "True",
                "control_plane": any(label in labels for label in CONTROL_PLANE_LABELS),
                "version": str((status.get("nodeInfo") or {}).get("kubeletVersion") or "") or None,
                "cordoned": cordoned,
                "conditions": sorted(
                    c["type"]
                    for c in status.get("conditions") or ()
                    if c.get("type") in ABNORMAL and c.get("status") == "True"
                ),
                "agent": self.inputs.agent(name),
                "zone": labels.get(ZONE_LABEL) or None,
                "pool": next((labels[label] for label in POOL_LABELS if labels.get(label)), None),
                "upgrade": upgrade(name, cordoned) if rollout is not None else None,
                "pods": None,
                "attention": None,
                **_no_marks(incidents=True),
            }

    # ------------------------------------------------------------ guards

    def _add_budgets(self, cordoned: frozenset[str]) -> tuple[Holding, ...]:
        holding = []
        for obj in sorted(self.owners.objects(BUDGET), key=key_of):
            key, spec = key_of(obj), obj.get("spec") or {}
            namespace = str(obj["metadata"].get("namespace") or "")
            row = self.guards[key] = {
                **_head(key),
                "state": "unknown",
                "allowed": None,
                "holds": [],
                "fail_closed": None,
                "services": [],
                "apps": [],
                "attention": None,
                **_no_marks(),
            }
            if not self.owners.listed(POD):
                continue
            raw = spec.get("selector")
            # policy/v1beta1: an empty selector matches no pods.
            old = obj.get("apiVersion") == "policy/v1beta1" and raw == {}
            try:
                selector = NOTHING if old else label_selector_from_dict(raw)
                pods = self.selected(namespace, selector)
                row["apps"] = _tally(pods)[:MOST_PART_APPS]
                healthy = sum(p.state in ANSWERS for p in pods)
                allowed = allowed_disruptions(spec, obj.get("status") or {}, len(pods), healthy).value
            except (SelectorError, IntOrPercentError):
                continue
            row.update(allowed=allowed, state="ok")
            if not pods:
                row["state"] = "no_pods"
            elif allowed == 0:
                stuck = [
                    p for p in pods if p.state in ANSWERS and p.node in cordoned and not bypasses_pdb(p.obj)
                ]
                if stuck and not any(p.state in ON_ITS_WAY for p in pods):
                    for pod in stuck:
                        pod.held(key)
                    row.update(state="blocking", holds=sorted({str(p.node) for p in stuck}), attention=NOW)
                    holding.append(Holding(key, namespace, selector))
                elif healthy == len(pods):
                    row.update(state="none_allowed", attention=NEXT_UPGRADE)
                else:
                    row["state"] = "none_now"
        return tuple(holding)

    def _add_webhooks(self) -> None:
        for kind in sorted(WEBHOOK_KINDS):
            for obj in self.owners.objects((WEBHOOK_GROUP, kind)):
                states, services, fail_closed = ["ok"], set[str](), False
                attention: list[str | None] = [None]
                for hook in obj.get("webhooks") or ():
                    service = (hook.get("clientConfig") or {}).get("service")
                    key = f"/Service/{service.get('namespace')}/{service.get('name')}" if service else None
                    if key is not None:
                        services.add(key)
                    if failure_policy(hook, str(obj.get("apiVersion") or ""))[0] != "Fail":
                        continue
                    fail_closed = True
                    state = "outside" if key is None else self._backend(key)
                    states.append(state)
                    if state == "down":
                        attention.append(NOW)
                    elif state in ("one_pod", "one_node") and intercepting_rules(hook):
                        attention.append(NEXT_UPGRADE)
                name = key_of(obj)
                self.guards[name] = {
                    **_head(name),
                    "state": min(states, key=WEBHOOK_ORDER.index),
                    "allowed": None,
                    "holds": [],
                    "fail_closed": fail_closed,
                    "services": sorted(services),
                    "apps": _tally(p for s in services for p in self._behind(s) or ())[:MOST_PART_APPS],
                    "attention": min(attention, key=ATTENTION_ORDER.index),
                    **_no_marks(),
                }

    def _behind(self, service_key: str) -> list[_Pod] | None:
        """The pods a Service selects; None when that is not known, or there is no such Service."""
        if not self.owners.listed(POD):
            return None
        service = self.owners.lookup(service_key)
        if service is None or not _selects(service):
            return None
        try:
            selector = label_selector_from_map(service["spec"]["selector"])
        except SelectorError:
            return None
        return self.selected(service_key.split("/", 3)[2], selector)

    def _backend(self, service_key: str) -> str:
        """The state of a webhook with this backend."""
        pods = self._behind(service_key)
        if pods is None:
            there = not self.owners.listed(SERVICE) or self.owners.lookup(service_key) is not None
            return "unknown" if there else "down"
        answering = [p for p in pods if p.state in ANSWERS]
        if not answering:
            return "down"
        if len(answering) == 1:
            return "one_pod"
        return "one_node" if len({p.node for p in answering}) == 1 else "ok"

    # ------------------------------------------------------------ ways to an app

    def _add_services(self) -> None:
        for obj in self.owners.objects(SERVICE):
            key = key_of(obj)
            pods, state, attention = self._behind(key), "ok", None
            if pods is None:
                state = "no_selector" if self.owners.listed(POD) or not _selects(obj) else "unknown"
            elif not pods:
                state = "no_pods"
            elif not any(p.state in ANSWERS for p in pods):
                state = "no_ready_pods"
                attention = None if any(p.state == STARTING for p in pods) else NOW
            self.ways[key] = {
                **_head(key),
                "type": (obj.get("spec") or {}).get("type") or "ClusterIP",
                "hosts": [],
                "services": [],
                "missing": [],
                "apps": _tally(pods or ())[:MOST_PART_APPS],
                "state": state,
                "attention": attention,
                **_no_marks(),
            }

    def _add_ingresses(self) -> None:
        known = self.owners.listed(SERVICE)
        for obj in self.owners.objects(INGRESS):
            key, spec = key_of(obj), obj.get("spec") or {}
            namespace = str(obj["metadata"].get("namespace") or "")
            targets = sorted({f"/Service/{namespace}/{name}" for name in _ingress_services(spec)})
            found = [self.ways[t] for t in targets if t in self.ways]
            missing = [t for t in targets if t not in self.ways] if known else []
            for service in found:
                if service["state"] == "no_pods":
                    service["attention"] = NOW  # somebody asks for it, and nothing answers
            state = "ok"
            if missing:
                state = "missing_service"
            elif any(s["state"] in ("no_ready_pods", "no_pods") for s in found):
                state = "no_ready_pods"
            elif not known or any(s["state"] == "unknown" for s in found):
                state = "unknown"
            hosts = [str(rule["host"]) for rule in spec.get("rules") or () if rule.get("host")]
            self.ways[key] = {
                **_head(key),
                "type": None,
                "hosts": list(dict.fromkeys(hosts))[:MOST_HOSTS],
                "services": [s["key"] for s in found] if known else targets,
                "missing": missing,
                "apps": [],
                "state": state,
                "attention": NOW if missing or any(s["attention"] == NOW for s in found) else None,
                **_no_marks(),
            }

    # ------------------------------------------------------------ apps

    def _add_apps(self, pods: Sequence[_Pod]) -> None:
        runs: dict[str, list[Obj]] = defaultdict(list)  # app -> its workloads, usually the one it is
        jobs: dict[str, list[Obj]] = defaultdict(list)  # CronJob -> its Jobs
        for kind, group in GROUPS.items():
            for obj in self.owners.objects((group, kind)):
                if not is_top_level(obj):
                    if kind == "Job":
                        jobs[_cron_job_of(obj)].append(obj)
                    continue
                if kind == "Job" and status_of(obj) == "complete":
                    self.finished_jobs += 1
                    continue
                runs[self.owners.top_of(obj)].append(obj)
        critical = {
            p.app for p in pods if (p.obj.get("spec") or {}).get("priorityClassName") in CRITICAL_CLASSES
        }
        for key in {*runs, *(p.app for p in self.alive)}:
            workloads, head = runs.get(key, ()), _head(key)
            keys = [key_of(w) for w in workloads]
            statuses = [
                _last_run(status_of(w), jobs.get(k, ())) for k, w in zip(keys, workloads, strict=True)
            ]
            open_jobs = [key_of(j) for k in keys for j in jobs.get(k, ()) if status_of(j) != "complete"]
            wanted = [r["desired"] or 0 for w in workloads if (r := replicas_of(w)) is not None]
            self.apps[key] = {
                **head,
                "system": head["namespace"] in SYSTEM_NAMESPACES | self.inputs.own_namespaces
                or key in critical
                or any(pod_spec_of(w).get("priorityClassName") in CRITICAL_CLASSES for w in workloads),
                "static": key in self.owners.static,
                "workloads": sorted({*keys, *open_jobs} - {key})[:MOST_PART_APPS],
                "status": min(statuses, key=APP_STATUS_ORDER.index) if statuses else None,
                "desired": sum(wanted) if wanted else None,
                "pods": None,
                "attention": None,
                **_no_marks(incidents=True),
            }

    def _count(self, pods: Sequence[_Pod]) -> None:
        on_node: dict[str, Counter[str]] = defaultdict(Counter)
        of_app: dict[str, Counter[str]] = defaultdict(Counter)
        for pod in pods:
            self.states[pod.state] += 1
            of_app[pod.app][pod.state] += 1
            if pod.node is not None:
                on_node[pod.node][pod.state] += 1
        for rows, counted in ((self.nodes, on_node), (self.apps, of_app)):
            for key, row in rows.items():
                row["pods"] = _states(counted.get(key, {}))

    # ------------------------------------------------------------ what the store knows

    def _part(self, key: str) -> Row | None:
        """The part of the map an object belongs to."""
        for rows in (self.apps, self.ways, self.guards):
            if key in rows:
                return rows[key]
        group, kind, _, name = key.split("/", 3)
        if (group, kind) == NODE:
            return self.nodes.get(name)  # a static pod's incident names its node in a namespace
        obj = self.owners.lookup(key)
        if obj is None:
            return None
        return self.apps.get(self.owners.of_pod(obj) if (group, kind) == POD else self.owners.top_of(obj))

    def _attach(self) -> tuple[list[Row], dict[str, int]]:
        """Puts findings and incidents on their parts. Gives the selections, and how many findings and
        incidents are about something the map does not draw."""
        selections, elsewhere = [], {"findings": 0, "incidents": 0}
        for finding in sorted(self.inputs.findings, key=_worst_first):
            head = {name: finding[name] for name in ("id", "kb_id", "severity")}
            part = self._part(finding["object_key"])
            if part is not None:
                part["open_findings"] += 1
                part["findings"].append(head)
            evidence = finding.get("evidence") or {}
            if isinstance(evidence.get("before"), list) and isinstance(evidence.get("after"), list):
                selections.append(_selection(finding, head, part))
            elif part is None:
                elsewhere["findings"] += 1
        for incident in sorted(self.inputs.incidents, key=_worst_first):
            head = {name: incident[name] for name in ("id", "type", "severity")}
            if incident["entity_kind"] == CLUSTER:
                self.whole_cluster.append(head)
                continue
            part = self._part(incident["entity_key"])
            if part is None or "incidents" not in part:
                elsewhere["incidents"] += 1
                continue
            part["open_incidents"] += 1
            part["incidents"].append(head)
        return selections, elsewhere

    def _judge(self) -> None:
        """What needs somebody now, or before the next upgrade."""
        for node in self.nodes.values():
            if _own_trouble(node) or _troubled(node["pods"]):
                node["attention"] = NOW
        for app in self.apps.values():
            missing = app["status"] == "degraded" and not any(app["pods"][s] for s in ON_ITS_WAY)
            if app["open_incidents"] or _troubled(app["pods"]) or app["status"] == "failed" or missing:
                app["attention"] = NOW
        for rows in (self.nodes, self.apps, self.ways, self.guards):
            for row in rows.values():
                if row["attention"] is None and row["findings"]:
                    row["attention"] = _of_severity(row["findings"][0]["severity"])
                for refs in ("findings", "incidents"):
                    if refs in row:
                        del row[refs][MOST_REFS:]

    def _needs(self, selections: Sequence[Row]) -> dict[str, int]:
        """How much needs somebody, each problem once: a pod that does is not counted as its node too."""
        apps, ways, guards = self.apps.values(), self.ways.values(), self.guards.values()
        every = (self.nodes.values(), apps, ways, guards, selections)
        return {
            "pods": sum(self.states[state] for state in NEEDS_SOMEBODY),
            "nodes": sum(_own_trouble(n) for n in self.nodes.values()),
            "apps": sum(a["attention"] == NOW and not _troubled(a["pods"]) for a in apps),
            "ways": sum(w["attention"] == NOW for w in ways),
            "guards": sum(g["attention"] == NOW and g["state"] != "blocking" for g in guards),
            "next_upgrade": sum(part["attention"] == NEXT_UPGRADE for rows in every for part in rows),
        }

    # ------------------------------------------------------------ the answer

    def _answer(self, pods: Sequence[_Pod], selections: list[Row], elsewhere: Row) -> Answer:
        alive, nodes = self.alive, sorted(self.nodes.values(), key=lambda n: str(n["name"]))
        level = "groups"
        if len(nodes) <= ALL_PODS_NODES and len(alive) <= ALL_PODS:
            level = "pods"
        elif len(nodes) <= ALL_NODES:
            level = "nodes"
        every = level == "pods"
        groups = _groups(nodes, self.inputs.rollout is not None) if level == "groups" else []
        lists: dict[str, tuple[Sequence[Any], Sequence[Any]]] = {
            "nodes": (
                nodes,
                _most([n for n in nodes if n["attention"]], MOST_NODES) if groups else nodes,
            ),
            "groups": (groups, _most(groups, MOST_GROUPS)),
            "apps": (list(self.apps.values()), _most(self.apps.values(), MOST_APPS[every])),
            "ways": (list(self.ways.values()), _most(self.ways.values(), MOST_OTHERS[every])),
            "guards": (list(self.guards.values()), _most(self.guards.values(), MOST_OTHERS[every])),
            "selections": (selections, _most(selections, MOST_OTHERS[every])),
            "pods": (alive, sorted(alive, key=_pod_order) if every else _one_of_each_app(alive)),
        }
        cache = self.inputs.cache
        content = {
            "synced": cache.synced(),
            "unread": _unread(cache),
            "behind": self.inputs.behind.row() if self.inputs.behind is not None else None,
            "level": level,
            "totals": {
                "nodes": len(nodes),
                "nodes_ready": sum(bool(n["ready"]) for n in nodes),
                "apps": len(self.apps),
                "pods": len(alive),
                "finished_jobs": self.finished_jobs,
                "states": _states(self.states),
                "attention": self._needs(selections),
                "elsewhere": elsewhere,
            },
            "upgrade": _upgrade(self.inputs.rollout),
            "incidents": self.whole_cluster,
            **{
                name: [p.row() for p in sent] if name == "pods" else sent for name, (_, sent) in lists.items()
            },
            "omitted": {name: len(whole) - len(sent) for name, (whole, sent) in lists.items()},
        }
        payload = _json(content)
        revision = hashlib.sha256(payload.encode()).hexdigest()[:16]
        head = _json({"revision": revision, "generated_at": format_time(self.inputs.now)})
        return Answer(revision, f"{head[:-1]},{payload[1:]}".encode())


# ---------------------------------------------------------------- small parts of the build


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _head(key: str) -> Row:
    _, kind, namespace, name = key.split("/", 3)
    return {"key": key, "kind": kind, "namespace": namespace, "name": name}


def _no_marks(*, incidents: bool = False) -> Row:
    marks: Row = {"open_findings": 0, "findings": []}
    return {**marks, "open_incidents": 0, "incidents": []} if incidents else marks


def _states(counted: Mapping[str, int]) -> dict[str, int]:
    return {state: counted.get(state, 0) for state in STATES}


def _troubled(pods: Mapping[str, int]) -> bool:
    return any(pods[state] for state in NEEDS_SOMEBODY)


def _own_trouble(node: Obj) -> bool:
    """Something about the node itself, not only about its pods."""
    return bool(not node["ready"] or node["conditions"] or node["open_incidents"])


def _worst_first(finding_or_incident: Obj) -> tuple[int, str]:
    return -severity_rank(finding_or_incident["severity"]), str(finding_or_incident["id"])


def _of_severity(severity: str) -> str | None:
    return NEXT_UPGRADE if severity_rank(severity) >= severity_rank("medium") else None


def _selects(service: Obj) -> bool:
    """Does this Service pick pods? Else its endpoints are kept elsewhere."""
    spec = service.get("spec") or {}
    return spec.get("type") != "ExternalName" and bool(spec.get("selector"))


def _cron_job_of(job: Obj) -> str:
    ref = controller_ref(job) or {}
    return f"{GROUPS['CronJob']}/{ref.get('kind')}/{job['metadata'].get('namespace') or ''}/{ref.get('name')}"


def _last_run(status: str, jobs: Iterable[Obj]) -> str:
    """A CronJob's own object never says that its Jobs fail, so the newest one that ended does."""
    ended = [job for job in jobs if status_of(job) in ("complete", "failed")]
    newest = max(ended, key=lambda job: str(job["metadata"].get("creationTimestamp") or ""), default=None)
    return "failed" if status == "scheduled" and newest and status_of(newest) == "failed" else status


def _tally(pods: Iterable[_Pod]) -> list[Row]:
    """Per app, how many of these pods there are and how many answer."""
    counted: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for pod in pods:
        counted[pod.app][0] += 1
        counted[pod.app][1] += pod.state in ANSWERS
    return [{"app": app, "pods": n, "ready": ready} for app, (n, ready) in sorted(counted.items())]


def _ingress_services(spec: Obj) -> set[str]:
    """Names of the Services an Ingress sends to (`networking.k8s.io/v1`, and the form before it)."""
    backends = [spec.get("defaultBackend"), spec.get("backend")]
    for rule in spec.get("rules") or ():
        backends += [path.get("backend") for path in (rule.get("http") or {}).get("paths") or ()]
    names = {(b.get("service") or {}).get("name") or b.get("serviceName") for b in backends if b}
    return {str(name) for name in names if name}


def _selection(finding: Obj, head: Row, part: Row | None) -> Row:
    evidence = finding["evidence"]
    own = _head(part["key"] if part is not None and "key" in part else finding["object_key"])
    before, after = ([str(n) for n in evidence[side]] for side in ("before", "after"))
    return {
        "object": own.pop("key"),
        **own,
        "field": finding.get("field"),
        "selector": evidence.get("selector"),
        "taint": evidence.get("taint"),
        "target_version": finding.get("target_version"),
        "before": before[:MOST_SET_NODES],
        "after": after[:MOST_SET_NODES],
        "before_count": len(before),
        "after_count": len(after),
        "attention": _of_severity(head["severity"]),
        "finding": head,
    }


def _upgrade(rollout: Obj | None) -> Row | None:
    if rollout is None:
        return None
    cohorts = rollout.get("cohorts") or {}
    return {
        "rollout_id": rollout["id"],
        "from_version": rollout["from_version"],
        "to_version": rollout["to_version"],
        "started_at": rollout["started_at"],
        "upgraded": len(cohorts.get("upgraded") or ()),
        "pending": len(cohorts.get("pending") or ()),
        "action": rollout.get("action"),
    }


def _group_key(node: Obj) -> str:
    return f"{node['zone'] or ''}/{node['pool'] or ''}"


def _groups(nodes: Iterable[Row], upgrading: bool) -> list[Row]:
    of_group: dict[str, list[Row]] = defaultdict(list)
    for node in nodes:
        of_group[_group_key(node)].append(node)
    return [
        {
            "key": key,
            "zone": rows[0]["zone"],
            "pool": rows[0]["pool"],
            "nodes": len(rows),
            "nodes_ready": sum(bool(n["ready"]) for n in rows),
            "cordoned": sum(n["cordoned"] for n in rows),
            "upgraded": sum(n["upgrade"] == "upgraded" for n in rows) if upgrading else None,
            "versions": dict(sorted(Counter(n["version"] or "unknown" for n in rows).items())),
            "pods": sum(sum(n["pods"].values()) - n["pods"][FINISHED] for n in rows),
            "attention_nodes": sum(n["attention"] is not None for n in rows),
        }
        for key, rows in sorted(of_group.items())
    ]


def _weight(row: Row) -> int:
    """How many pods or nodes a part is about."""
    pods = row.get("pods")
    if isinstance(pods, dict):
        return sum(pods.values())
    if isinstance(pods, int):
        return pods
    return int(row["before_count"]) if "before_count" in row else sum(a["pods"] for a in row["apps"])


def _place(row: Row) -> tuple[str, str, str]:
    return (
        str(row.get("namespace") or ""),
        str(row.get("name") or ""),
        str(row.get("key") or row.get("object")),
    )


def _most(rows: Iterable[Row], most: int) -> list[Row]:
    """The rows by namespace and name. Too many: those that need attention, then those with the most pods."""
    out = sorted(rows, key=_place)
    if len(out) > most:
        out.sort(key=_rank)  # stable, so equals stay in the order of their names
        out = sorted(out[:most], key=_place)
    return out


def _rank(row: Row) -> tuple[int, int]:
    attention = NOW if row.get("attention_nodes") else row.get("attention")
    return ATTENTION_ORDER.index(attention), -_weight(row)


def _pod_order(pod: _Pod) -> tuple[str, str]:
    return pod.namespace, pod.name


def _one_of_each_app(pods: Iterable[_Pod]) -> list[_Pod]:
    """The pods that need somebody, at most `MOST_PODS`: one of each app before the second of any."""
    seen: Counter[str] = Counter()
    ranked = []
    for pod in sorted((p for p in pods if p.state in NEEDS_SOMEBODY), key=_pod_order):
        ranked.append((seen[pod.app], pod))
        seen[pod.app] += 1
    ranked.sort(key=lambda entry: entry[0])
    return sorted((pod for _, pod in ranked[:MOST_PODS]), key=_pod_order)


def resources_read(cache: ClusterCache) -> set[str]:
    """The names of the resources the map is drawn from. One the cluster does not have is not among them."""
    return {r.name for r in cache.resources() if (r.group, r.kind) in READ}


def _unread(cache: ClusterCache) -> list[str]:
    """The resources of the map that could not be listed."""
    waiting = set(cache.pending())
    return sorted(name for name in resources_read(cache) - waiting if cache.count(name) is None)


# ---------------------------------------------------------------- more of a large cluster


def part_pods(
    cache: ClusterCache, built: Built, *, now: datetime, node: str | None = None, app: str | None = None
) -> list[Row]:
    """The pods of one node or one app that have not finished, those that need somebody first."""
    owners, young_after = _Owners(cache), _young_after(built.pods_as_of or now)
    parts = (app or "").split("/", 3)
    if app is not None and len(parts) != 4:
        return []
    found = []
    for obj in owners.objects(POD):
        if node is not None and (obj.get("spec") or {}).get("nodeName") != node:
            continue
        if app is not None and (
            (obj["metadata"].get("namespace") or "") != parts[2] or owners.of_pod(obj) != app
        ):
            continue
        state, reason = pod_state(obj, young_after)
        if state == FINISHED:
            continue
        pod = _Pod(obj, owners.of_pod(obj), state, reason)
        if state == READY and pod.node in built.cordoned and not bypasses_pdb(obj):
            labels = obj["metadata"].get("labels") or {}
            holds = (h for h in built.holding if h.namespace == pod.namespace and h.selector.matches(labels))
            if (budget := next(holds, None)) is not None:
                pod.held(budget.key)
        found.append(pod)
    return sorted((pod.row() for pod in found), key=pod_place)


def pod_place(pod: Row) -> tuple[int, str, str]:
    return int(pod["state"] not in NEEDS_SOMEBODY), pod["namespace"], pod["name"]


def group_nodes(built: Built, group: str) -> list[Row]:
    """The nodes of a zone and pool, those that need attention first."""
    return sorted((n for n in built.nodes if _group_key(n) == group), key=node_place)


def node_place(node: Row) -> tuple[int, str, str]:
    return ATTENTION_ORDER.index(node["attention"]), node["name"], ""


# ---------------------------------------------------------------- one answer for many


class MapService:
    """Builds the map when somebody asks. Requests that come during a build share it, and an answer is used
    again for a while: longer when it takes longer to build. Safe to call from any thread or event loop."""

    def __init__(
        self,
        inputs: Callable[[], MapInputs],
        *,
        large: Callable[[], bool],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inputs = inputs
        self._large = large
        self._clock = clock
        self._worker: ThreadPoolExecutor | None = None  # from the first request on
        self._lock = threading.Lock()
        self._building: Future[Built] | None = None
        self._last: Built | None = None
        self._use_until = 0.0

    def current(self) -> Future[Built]:
        """The answer in use, or the build that replaces it. Does not wait."""
        with self._lock:
            if self._building is not None:
                return self._building
            if self._last is not None and self._clock() < self._use_until:
                done: Future[Built] = Future()
                done.set_result(self._last)
                return done
            if self._worker is None:
                self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kubepulse-map")
            self._building = self._worker.submit(self._build)
            return self._building

    def _build(self) -> Built:
        started = self._clock()
        try:
            built = build_map(self._inputs())
        except BaseException:
            with self._lock:
                self._building = None
            raise
        ended = self._clock()
        MAP_BUILD_SECONDS.observe(ended - started)
        reuse = REUSE_MAX_S if self._large() else REUSE_BUILDS * (ended - started)
        with self._lock:
            if self._last is not None and self._last.answer.revision == built.answer.revision:
                # Nothing in it changed, so clients keep what they have. The rows beside it are new.
                built = dataclasses.replace(built, answer=self._last.answer)
            self._last = built
            self._use_until = ended + min(max(reuse, REUSE_MIN_S), REUSE_MAX_S)
            self._building = None
        return built

    def close(self) -> None:
        with self._lock:
            worker, self._worker, self._building = self._worker, None, None
        if worker is not None:
            worker.shutdown(wait=False, cancel_futures=True)
