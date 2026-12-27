"""The development scenarios as inputs for the plan of a fix: a finding with its entry and cluster, or an
incident with its change records and cluster.

The findings come from the analyzer itself (`remediationfixtures`, `upgradefixtures`). The incidents have
the shape of the recorded runs on kind, cut down to the objects a fix touches. Change records go through
the same reduction as in core, so a value KubePulse hides is hidden here too.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

from incidentfixtures import T0, configmap, deployment, mf, pod, record, ts
from kubepulse.fixer.allow import AllowList
from kubepulse.fixes.choose import ChooseConfig, Prepared, prepare_finding, prepare_incident
from kubepulse.fixes.for_incidents import incident_case
from kubepulse.fixes.model import ACTIONS, Plan, Policy
from kubepulse.fixes.plan import plan_finding, plan_incident
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.remediation.provider import (
    Attempt,
    AttemptSink,
    JsonSchema,
    Message,
    ProviderError,
    ProviderResult,
)
from kubepulse.snapshot.model import Snapshot
from upgradefixtures import Case

from conftest import REPO_ROOT, k8s_node, snapshot_of
from remediationfixtures import s1_entry, s1_finding, s1_snapshot

REVISION = "deployment.kubernetes.io/revision"
RESTARTED = "kubectl.kubernetes.io/restartedAt"
COREDNS = "v1/ConfigMap/kube-system/coredns"
COREFILE = """.:53 {
    errors
    kubernetes cluster.local in-addr.arpa ip6.arpa {
       ttl 30
    }
    cache 30
}
"""


@dataclass(frozen=True)
class World:
    """One incident (§9) with what core holds about it."""

    incident: dict[str, Any]
    changes: list[dict[str, Any]]
    objects: list[dict[str, Any]] = field(default_factory=list)

    @property
    def snapshot(self) -> Snapshot:
        snapshot: Snapshot = snapshot_of(self.objects, current="1.31")
        return snapshot

    def plan(self, policy: Policy | None = None, **options: Any) -> Plan:
        return plan_incident(
            self.incident, self.changes, self.snapshot, policy or allow_all(self.objects), now=T0, **options
        )

    def prepare(self, config: ChooseConfig | None = None, **options: Any) -> Prepared:
        case = incident_case(self.incident, self.changes, self.snapshot, T0)
        return prepare_incident(self.plan(**options), case, config or ChooseConfig())


def allow(*namespaces: str, objects: Iterable[str] = (), actions: Iterable[str] = ACTIONS) -> Policy:
    allowed = AllowList.from_flags(namespaces, objects, own_namespace="kubepulse-system")
    return Policy(allowed, frozenset(actions))


def allow_all(objects: Iterable[Mapping[str, Any]]) -> Policy:
    """Every namespace of these objects that the fixer accepts, and CoreDNS and the BGP peers by name."""
    found = {o["metadata"].get("namespace") for o in objects} - {None, "kube-system"}
    peers = [f"{o['apiVersion']}/BGPPeer//{o['metadata']['name']}" for o in objects if o["kind"] == "BGPPeer"]
    return allow(*found, objects=[COREDNS, *peers])


def plan_case(case: Case, policy: Policy | None = None, **options: Any) -> Plan:
    policy = policy or allow_all(case.snapshot.objects)
    return plan_finding(case.finding, case.entry, case.snapshot, policy, **options)


def prepare_case(case: Case, config: ChooseConfig | None = None, **options: Any) -> Prepared:
    config = config or ChooseConfig()
    return prepare_finding(plan_case(case, **options), case.finding, case.entry, case.snapshot, config)


def real_kb(case: Case) -> Case:
    """The same cluster, with the finding and the entry of the real knowledge base."""
    path = next((REPO_ROOT / "kb").rglob(f"{case.entry.id}.yaml"))
    entry = KBEntry.from_dict(yaml.safe_load(path.read_text(encoding="utf-8")))
    target = str(case.finding["target_version"])
    found = analyze(case.snapshot, [entry], target=target, include_readiness=True).to_dict()["findings"]
    name = case.finding["object"]["name"]
    return Case(case.snapshot, entry, next(f for f in found if f["object"]["name"] == name))


class Answers:
    """A stand-in for the model. It gives these answers in turn and remembers what it was asked."""

    name = "openai-compatible"
    model = "stand-in"

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[list[Message], JsonSchema]] = []

    async def complete(
        self,
        messages: Sequence[Message],
        schema: JsonSchema,
        *,
        temperature: float,
        max_tokens: int,
        seed: int | None,
        on_attempt: AttemptSink | None = None,
    ) -> ProviderResult:
        self.asked.append((list(messages), schema))
        answer = self.answers[len(self.asked) - 1]
        failed = isinstance(answer, ProviderError)
        content = None if failed else answer if isinstance(answer, str) else json.dumps(answer)
        attempt = Attempt(
            ts=ts(0),
            latency_ms=1000,
            outcome=answer.kind if failed else "ok",
            structured_output=True,
            response=content,
            tokens_in=900,
            tokens_out=60,
        )
        if on_attempt is not None:
            await on_attempt(attempt)
        if failed:
            raise answer
        assert content is not None
        return ProviderResult(content, "stand-in-7b", (attempt,), structured_output=True)


def with_uids(case: Case) -> Case:
    """The same case, with the uids that every live object has."""
    objects = copy.deepcopy(list(case.snapshot.objects))
    for obj in objects:
        obj["metadata"].setdefault("uid", f"uid-{obj['kind']}-{obj['metadata']['name']}")
    current = str(case.snapshot.meta.current_version)
    return Case(snapshot_of(objects, current=current), case.entry, case.finding)


def s1() -> Case:
    return Case(s1_snapshot(), s1_entry(), s1_finding())


# ---------------------------------------------------------------- incidents


def incident(
    type_: str,
    key: str,
    *,
    rule: str | None = None,
    cause: Any = None,
    linked: Iterable[Any] = (),
    opened: str = "",
    **fields: Any,
) -> dict[str, Any]:
    """A §9 document. `cause` and `linked` are change records."""
    kind = "cluster" if key == "cluster" else "node" if key.startswith("/Node/") else "workload"
    return {
        "id": "i_0000000000000001",
        "entity": {"kind": kind, "key": key},
        "state": "open",
        "opened_at": opened or ts(60),
        "type": type_,
        "severity": "high",
        "likely_cause": "",
        "cause": {"rule": rule or type_, "change_id": cause.id if cause else None, "confidence": 0.8},
        "affected": {"pods": 1, "nodes": [], "pod_keys": [], "workloads": []},
        "triggers": [{"kind": "reason", "ref": "/Pod/x", "ts": ts(30)}],
        "linked_changes": [c.id for c in linked],
        **fields,
    }


def world(document: dict[str, Any], changes: Iterable[Any], *objects: dict[str, Any]) -> World:
    return World(document, [c.document() for c in changes], list(objects))


def memory_node(name: str = "worker", memory: str = "8145428Ki") -> dict[str, Any]:
    node = k8s_node(name)
    node["status"] = {"allocatable": {"cpu": "4", "memory": memory}}
    return node


def template_hash(deployment: Mapping[str, Any]) -> str:
    text = json.dumps(deployment["spec"]["template"], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:10]


def replica_set(owner: Mapping[str, Any], revision: int, *, ready: int, made: str) -> dict[str, Any]:
    """The ReplicaSet that the Deployment controller makes for this state of a Deployment."""
    name, namespace = owner["metadata"]["name"], owner["metadata"]["namespace"]
    number = template_hash(owner)
    template = copy.deepcopy(owner["spec"]["template"])
    template["metadata"]["labels"]["pod-template-hash"] = number
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {
            "name": f"{name}-{number}",
            "namespace": namespace,
            "uid": f"uid-rs-{number}",
            "creationTimestamp": made,
            "annotations": {REVISION: str(revision)},
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "name": name,
                    "uid": owner["metadata"]["uid"],
                    "controller": True,
                }
            ],
        },
        "spec": {"replicas": ready, "template": template},
        "status": {"replicas": ready, "readyReplicas": ready} if ready else {"replicas": 0},
    }


def rollout(*versions: Mapping[str, Any], ready: Iterable[int], done: bool = False) -> list[dict[str, Any]]:
    """A Deployment that went through these versions, the last one 10 s after T0. `ready` has the ready
    pods of each, and `done` says that the controller has finished the last one."""
    now = copy.deepcopy(dict(versions[-1]))
    now["metadata"]["annotations"] = {REVISION: str(len(versions))}
    reason = "NewReplicaSetAvailable" if done else "ReplicaSetUpdated"
    now["status"]["conditions"] = [
        {"type": "Available", "status": "True", "lastTransitionTime": ts(-3000)},
        {"type": "Progressing", "status": "True", "reason": reason, "lastTransitionTime": ts(-3000)},
    ]
    start = 10 - 1000 * (len(versions) - 1)
    return [
        now,
        *(
            replica_set(version, number, ready=pods, made=ts(start + 1000 * (number - 1)))
            for number, (version, pods) in enumerate(zip(versions, ready, strict=True), start=1)
        ),
    ]


def edited(obj: Mapping[str, Any], change: Any, *, seconds: float = 10) -> dict[str, Any]:
    """The object after someone changed it with kubectl. `change` edits a copy in place."""
    out = copy.deepcopy(dict(obj))
    change(out)
    metadata = out["metadata"]
    metadata["resourceVersion"] = str(int(metadata["resourceVersion"]) + 1)
    if "generation" in metadata:
        metadata["generation"] += 1
    metadata["managedFields"] = [mf("kubectl-patch", ts(seconds), api_version=out["apiVersion"])]
    return out


def container_of(workload: Mapping[str, Any]) -> dict[str, Any]:
    container: dict[str, Any] = workload["spec"]["template"]["spec"]["containers"][0]
    return container


def key_of(workload: Mapping[str, Any]) -> str:
    metadata = workload["metadata"]
    return f"apps/{workload['kind']}/{metadata['namespace']}/{metadata['name']}"


def s14() -> World:
    """A new image that does not exist. The old pods still run."""
    old = deployment()
    new = edited(old, lambda d: container_of(d).update(image="kind-registry:5000/s14-web:v2"))
    change = record("update", old, new)
    failing = pod(
        "s14-web-new",
        template_hash=template_hash(new),
        image="kind-registry:5000/s14-web:v2",
        phase="Pending",
        ready=False,
        waiting=("ImagePullBackOff", "not found"),
    )
    cause = (
        "The image or tag doesn't exist: kind-registry:5000/s14-web:v2. "
        f"Likely trigger: change {change.id} at {ts(10)} by kubectl-patch"
    )
    document = incident("image_pull", key_of(new), rule="image_pull.not_found", cause=change, linked=[change])
    document["likely_cause"] = cause
    return world(document, [change], *rollout(old, new, ready=[3, 0]), failing, memory_node())


def s8() -> World:
    """A new version whose readiness probe asks the wrong port. Its env literal is hidden."""
    old = deployment("s8-web", "s8", env=[{"name": "APP_VERSION", "value": "v1"}])

    def break_it(d: dict[str, Any]) -> None:
        container_of(d)["env"] = [{"name": "APP_VERSION", "value": "v2"}]
        container_of(d)["readinessProbe"]["httpGet"]["port"] = 8081

    new = edited(old, break_it)
    change = record("update", old, new)
    document = incident("probe_failure", key_of(new), cause=change, linked=[change])
    return world(document, [change], *rollout(old, new, ready=[3, 0]), memory_node())


def oom_app(limit: str | None = "64Mi", request: str | None = "32Mi") -> dict[str, Any]:
    app = deployment("s7-mem", "s7", replicas=1, available=0, configmap="s7-alloc")
    resources = {"limits": {"memory": limit}} if limit else {}
    if request:
        resources["requests"] = {"memory": request}
    container_of(app)["resources"] = resources
    return app


def killed_pod(app: Mapping[str, Any], limit: str | None = None) -> dict[str, Any]:
    """A pod of `app` whose container was killed for its memory. `limit` is the pod's own limit."""
    name, namespace = app["metadata"]["name"], app["metadata"]["namespace"]
    out = pod(
        f"{name}-1",
        namespace=namespace,
        owner=name,
        template_hash=template_hash(app),
        node="worker",
        ready=False,
        waiting=("CrashLoopBackOff", "back-off"),
        last=("OOMKilled", 137, ts(20)),
        restarts=3,
    )
    out["spec"]["containers"][0]["resources"] = copy.deepcopy(container_of(app).get("resources") or {})
    if limit is not None:
        out["spec"]["containers"][0]["resources"]["limits"] = {"memory": limit}
    return out


def s7(*, memory: str = "8145428Ki", app: dict[str, Any] | None = None) -> World:
    """The app takes more memory after a change to its ConfigMap, whose data is hidden."""
    app = app or oom_app()
    old = configmap("s7-alloc", {"target_mib": "20"}, "s7")
    change = record("update", old, edited(old, lambda c: c["data"].update(target_mib="150")))
    document = incident("oom", key_of(app), cause=change, linked=[change])
    objects = [*rollout(app, ready=[0], done=True), killed_pod(app), memory_node(memory=memory), old]
    return world(document, [change], *objects)


def s5() -> World:
    """A cluster DNS setting that no name survives."""
    old = configmap("coredns", {"Corefile": COREFILE}, "kube-system")
    new = edited(old, lambda c: c["data"].update(Corefile=COREFILE.replace("cluster.local", "cluster.wrong")))
    change = record("update", old, new)
    document = incident("network", "cluster", cause=change, linked=[change])
    return world(document, [change], new, memory_node())


def s15() -> World:
    """A node that is off. Its controller's taints are the only linked changes."""
    old = memory_node("worker-2")
    old["metadata"].update(uid="uid-node", resourceVersion="7")
    new = copy.deepcopy(old)
    new["spec"]["taints"] = [{"key": "node.kubernetes.io/unreachable", "effect": "NoExecute"}]
    new["metadata"]["resourceVersion"] = "8"
    new["metadata"]["managedFields"] = [mf("kube-controller-manager", ts(5), api_version="v1")]
    change = record("update", old, new)
    document = incident("node_down", "/Node//worker-2", rule="node_down.unreachable", linked=[change])
    return world(document, [change], new)


def s4() -> World:
    """Large packets get lost on one node: a detection about the node, with no change behind it."""
    return world(incident("network", "/Node//worker"), [], memory_node())
