"""A stand-in for kubectl and a three-node cluster, so that the hooks of the E3 cases and the judge can run
without Docker (experiments/tests/test_e3_cases.py).

It holds whatever a case applies and moves the pods of its workloads the way Kubernetes would:
- Deployments, StatefulSets and DaemonSets roll out within their limits, and a pod whose image does not exist
  never starts;
- pods go to nodes by selector, taint, affinity and spread rule, and wait when no node fits;
- a drain evicts pod by pod, and gives up at its timeout when a budget allows no eviction;
- every new pod passes the admission webhooks, and a strict webhook without a ready backend refuses it.
It proves that the scripts fit together. It proves nothing about Kubernetes: that is what the reference runs
on a real cluster are for.

STANDIN_DIR holds the state (<context>.json), every call (calls.jsonl), and world.json, which says what the
objects cannot (all keys are optional):
  missing    images that no registry has
  digests    {"repo:tag": "sha256:..."} of images that a manifest names by tag
  pages      {"container:port": "text"}, what a ready pod answers there
  start_s    {"app": seconds} from the start of a pod until it is ready
  only_on    {"app": [node]}: its pods need something that only these nodes have, and never start elsewhere
  versions   {"part of a context": "1.23"} (default "1.31"). A 1.23 control plane has the labels and the taint
             of that version, and up to 1.26 the old seccomp annotation fills the field of a new pod
  profiles   the seccomp files that the nodes have. A pod that asks for another file never starts
  crashes    parts of an argument with which a program stops at once
  paths      {"container": [path]}: the pages that the app has. A probe for another one always fails
  corefile   the text of ConfigMap kube-system/coredns. A `match` in it denies the names that fit
  needs_mi   {"container": MiB}: with a smaller memory limit it is killed, again and again
  feeds      {path: text}, what the service answers whose path the pods read from a mounted ConfigMap
  served     {"group/version": last Kubernetes version that has it}, for `apply --dry-run=server`
  fields     {kind: [the top-level fields that it knows]}, for the same
STANDIN_DIR/stopped holds the names of the containers that `docker stop` has ended, one per line: a node with
such a name is down, and with a registry among them no pod gets an image from localhost.
  admission  {"webhook configuration": {"deny_image": regex, "message": "..."} or {"add_labels": {...}}}
"""

# ruff: noqa: T201 - it prints what kubectl would

from __future__ import annotations

import copy
import datetime
import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NoReturn

import yaml

Obj = dict[str, Any]
REVISION = "deployment.kubernetes.io/revision"
HOSTNAME = "kubernetes.io/hostname"
SECCOMP = "seccomp.security.alpha.kubernetes.io/pod"
ROLE = "node-role.kubernetes.io/control-plane"
OLD_ROLE = "node-role.kubernetes.io/master"
WORKLOADS = ("Deployment", "StatefulSet", "DaemonSet")
CPUS = 8  # of every node
CLUSTER_WIDE = ("RuntimeClass",)  # of the kinds that a case brings along
VALUES = ("--context", "-n", "-l", "-o", "-f", "--type", "--patch-file", "--raw")


def fail(text: str) -> NoReturn:
    sys.stderr.write(text + "\n")
    sys.exit(1)


def key(obj: Mapping[str, Any]) -> str:
    meta = obj["metadata"]
    return f"{obj['kind']}/{meta.get('namespace') or ''}/{meta['name']}"


def requirement(rule: Mapping[str, Any], labels: Mapping[str, str]) -> bool:
    value, values = labels.get(rule["key"]), rule.get("values") or []
    tests = {
        "In": value in values,
        "NotIn": value not in values,
        "Exists": value is not None,
        "DoesNotExist": value is None,
    }
    return tests[rule["operator"]]


def matches(selector: Mapping[str, Any] | None, labels: Mapping[str, str]) -> bool:
    """A label selector; None selects nothing, as in a budget without one."""
    if selector is None:
        return False
    same = all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items())
    return same and all(requirement(r, labels) for r in selector.get("matchExpressions") or [])


def matches_text(selector: str, labels: Mapping[str, str]) -> bool:
    """The form of `kubectl -l`: a=b, a, !a, joined by commas."""
    for part in filter(None, selector.split(",")):
        name, has_value, value = part.lstrip("!").partition("=")
        if part.startswith("!") == (name in labels) or (has_value and labels.get(name) != value):
            return False
    return True


def scaled(value: int | str, of: int, up: bool = True) -> int:
    if isinstance(value, int):
        return value
    part = int(value.rstrip("%")) * of
    return -(-part // 100) if up else part // 100


def tolerated(taint: Mapping[str, Any], tolerations: list[Obj]) -> bool:
    return any(
        (not t.get("key") or t["key"] == taint["key"])
        and (t.get("operator") == "Exists" or (t.get("value") or "") == (taint.get("value") or ""))
        and (not t.get("effect") or t["effect"] == taint["effect"])
        for t in tolerations
    )


class Cluster:
    def __init__(self, path: Path, world: Obj | None = None) -> None:
        self.path = path
        if world is None:
            file = path.parent / "world.json"
            world = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
        self.world: Obj = world
        nodes: Obj = {
            n: {"labels": {HOSTNAME: n, "kubernetes.io/os": "linux"}, "taints": []}
            for n in ("control-plane", "worker", "worker2")
        }
        old = self.version == "1.23"
        nodes["control-plane"]["labels"] |= {ROLE: ""} | ({OLD_ROLE: ""} if old else {})
        nodes["control-plane"]["taints"].append({"key": OLD_ROLE if old else ROLE, "effect": "NoSchedule"})
        fresh: Obj = {"objects": {}, "nodes": nodes, "revisions": {}, "pods": [], "made": 0}
        if text := world.get("corefile"):
            meta = {"name": "coredns", "namespace": "kube-system"}
            dns = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta, "data": {"Corefile": text}}
            fresh["objects"][key(dns)] = dns
        self.state: Obj = json.loads(path.read_text(encoding="utf-8")) if path.exists() else fresh

    @property
    def version(self) -> str:
        known = self.world.get("versions", {})
        return next((v for part, v in known.items() if part in self.path.name), "1.31")

    def save(self) -> None:
        new = self.path.with_suffix(".new")
        new.write_text(json.dumps(self.state), encoding="utf-8")
        new.replace(self.path)

    def stopped(self) -> list[str]:
        file = self.path.parent / "stopped"
        return file.read_text(encoding="utf-8").split() if file.exists() else []

    def resolves(self, name: str) -> bool:
        dns = self.state["objects"].get("ConfigMap/kube-system/coredns")
        denied = re.findall(r'match "([^"]+)"', dns["data"]["Corefile"]) if dns else []
        return not any(re.search(pattern, name) for pattern in denied)

    # ------------------------------------------------------------ pods
    def workloads(self) -> list[Obj]:
        return [o for o in self.state["objects"].values() if o["kind"] in WORKLOADS]

    def pods(self, owner: str) -> list[Obj]:
        return [p for p in self.state["pods"] if p["owner"] == owner]

    def newest(self, owner: str) -> int:
        """The number in the names of the newest version's pods. It stays when a version comes back."""
        number: int = self.state["revisions"][owner][-1]["set"]
        return number

    def template(self, pod: Obj) -> Obj:
        found: Obj = next(
            r["template"] for r in self.state["revisions"][pod["owner"]] if r["set"] == pod["revision"]
        )
        return found

    def labels(self, pod: Obj) -> Obj:
        found: Obj = self.template(pod)["metadata"]["labels"]
        return found

    def namespace(self, pod: Obj) -> str:
        return str(pod["owner"].split("/")[1])

    def starts(self, pod: Obj) -> bool:
        images = [c["image"] for c in self.template(pod)["spec"]["containers"]]
        down = self.stopped()
        if pod["node"] in down or (
            any("registry" in d for d in down) and any("localhost:" in i for i in images)
        ):
            return False
        fits = self.world.get("only_on", {}).get(pod["owner"].split("/")[2], [pod["node"]])
        files = {p.get("localhostProfile") for p in self.seccomp(pod)} - {None}
        return (
            pod["node"] in fits
            and not set(images) & set(self.world.get("missing", []))
            and files <= set(self.world.get("profiles", []))
            and not self.crashes(pod)
            and not self.starved(pod)
            and self.variables(pod) is not None
        )

    def crashes(self, pod: Obj) -> bool:
        words = [w for c in self.template(pod)["spec"]["containers"] for w in c.get("args") or []]
        return any(part in word for part in self.world.get("crashes", []) for word in words)

    def starved(self, pod: Obj) -> list[str]:
        """The containers that may use less memory than they need."""
        out = []
        for c in self.template(pod)["spec"]["containers"]:
            limit = str(((c.get("resources") or {}).get("limits") or {}).get("memory", ""))
            if limit.endswith("Mi") and int(limit[:-2]) < self.world.get("needs_mi", {}).get(c["name"], 0):
                out.append(c["name"])
        return out

    def variables(self, pod: Obj) -> Obj | None:
        """The variables that a pod got from ConfigMaps, or None when a key is missing. It keeps what it
        started with, whatever happens to the ConfigMap later."""
        if "env" in pod:
            kept: Obj = pod["env"]
            return kept
        env = {}
        for c in self.template(pod)["spec"]["containers"]:
            for var in c.get("env") or []:
                if ref := (var.get("valueFrom") or {}).get("configMapKeyRef"):
                    data = self.settings(self.namespace(pod), ref["name"])
                    if ref["key"] in data:
                        env[var["name"]] = data[ref["key"]]
                    elif not ref.get("optional"):
                        return None
        pod["env"] = env
        return env

    def settings(self, namespace: str, name: str) -> Obj:
        found = self.state["objects"].get(f"ConfigMap/{namespace}/{name}") or {}
        data: Obj = found.get("data") or {}
        return data

    def feed(self, pod: Obj, script: str) -> str | None:
        """What a pod gets that asks for http://SERVICE/$(cat FILE), FILE being a key of a mounted
        ConfigMap."""
        file = re.search(r"http://[a-z-]+/\$\(cat (/[a-z]+)/([a-z-]+)\)", script)
        if not file:
            fail(f"stand-in: not supported: {script}")
        spec = self.template(pod)["spec"]
        mount = next(m for c in spec["containers"] for m in c["volumeMounts"] if m["mountPath"] == file[1])
        volume = next(v for v in spec["volumes"] if v["name"] == mount["name"])
        path = self.settings(self.namespace(pod), volume["configMap"]["name"])[file[2]]
        text: str | None = self.world.get("feeds", {}).get(path)
        return text

    def probed(self, pod: Obj) -> bool:
        """Does every readiness probe get an answer that counts?"""
        for c in self.template(pod)["spec"]["containers"]:
            probe = c.get("readinessProbe") or {}
            path = (probe.get("httpGet") or {}).get("path")
            asked = " ".join((probe.get("exec") or {}).get("command") or [])
            if not all(map(self.resolves, re.findall(r"[a-z.-]+\.cluster\.local", asked))):
                return False
            if "$(cat " in asked and self.feed(pod, asked) is None:
                return False
            if path and path not in self.world.get("paths", {}).get(c["name"], [path]):
                return False
        return True

    def seccomp(self, pod: Obj) -> list[Obj]:
        """The profile of each container that has one."""
        spec = self.converted(self.template(pod))["spec"]
        whole = (spec.get("securityContext") or {}).get("seccompProfile")
        own = [(c.get("securityContext") or {}).get("seccompProfile") or whole for c in spec["containers"]]
        return [p for p in own if p]

    def converted(self, pod: Obj) -> Obj:
        """The pod as this version of the API server stores it."""
        value = ((pod.get("metadata") or {}).get("annotations") or {}).get(SECCOMP)
        security = pod["spec"].get("securityContext") or {}
        if not value or security.get("seccompProfile") or int(self.version.split(".")[1]) > 26:
            return pod
        profile = {"type": "RuntimeDefault"}
        if value.startswith("localhost/"):
            profile = {"type": "Localhost", "localhostProfile": value.removeprefix("localhost/")}
        return {**pod, "spec": {**pod["spec"], "securityContext": {**security, "seccompProfile": profile}}}

    def ready(self, pod: Obj) -> bool:
        wait = self.world.get("start_s", {}).get(pod["owner"].split("/")[2], 0)
        up = pod["node"] is not None and self.starts(pod) and time.time() >= pod["started"] + wait
        return up and self.probed(pod)

    def drop(self, pods: list[Obj]) -> None:
        down = self.stopped()
        gone = {p["id"] for p in pods if p["node"] not in down}
        self.state["pods"] = [p for p in self.state["pods"] if p["id"] not in gone]

    def add(self, owner: str, name: str, node: str | None = None) -> bool:
        template = self.state["revisions"][owner][-1]["template"]
        if isinstance(self.admit(template, owner.split("/")[1]), str):
            return False
        self.state["made"] += 1
        pod = {"id": self.state["made"], "owner": owner, "name": name, "revision": self.newest(owner)}
        pod["made"] = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.state["pods"].append({**pod, "node": node, "started": time.time() if node else None})
        return True

    # ------------------------------------------------------------ controllers
    def roll_deployment(self, app: Obj) -> None:
        owner, want, newest = key(app), app["spec"].get("replicas", 1), self.newest(key(app))
        limits = (app["spec"].get("strategy") or {}).get("rollingUpdate") or {}
        surge = scaled(limits.get("maxSurge", "25%"), want)
        away = scaled(limits.get("maxUnavailable", "25%"), want, up=False)
        away = away or (0 if surge else 1)
        if (app["spec"].get("strategy") or {}).get("type") == "Recreate":
            surge, away = 0, want
        spare = sum(map(self.ready, self.pods(owner))) - (want - away)
        for pod in sorted((p for p in self.pods(owner) if p["revision"] != newest), key=self.ready):
            if not self.ready(pod):
                self.drop([pod])
            elif spare > 0:
                self.drop([pod])
                spare -= 1
        new = [p for p in self.pods(owner) if p["revision"] == newest]
        self.drop(sorted(new, key=self.ready)[: max(len(new) - want, 0)])
        room = want + surge - len(self.pods(owner))
        for _ in range(min(want - len(new), room)):
            self.add(owner, f"{app['metadata']['name']}-{newest}-{self.state['made'] + 1}")

    def roll_stateful_set(self, app: Obj) -> None:
        owner, want, name = key(app), app["spec"].get("replicas", 1), app["metadata"]["name"]
        have = {p["name"]: p for p in self.pods(owner)}
        names = [f"{name}-{i}" for i in range(want)]
        self.drop([p for n, p in have.items() if n not in names])
        for pod_name in names:
            if pod_name not in have:
                self.add(owner, pod_name)
                return
            if not self.ready(have[pod_name]):
                return
        old = [n for n in names if have[n]["revision"] != self.newest(owner)]
        if old:
            self.drop([have[old[-1]]])

    def roll_daemon_set(self, app: Obj) -> None:
        owner, spec = key(app), app["spec"]["template"]["spec"]
        pods = {p["node"]: p for p in self.pods(owner)}
        chosen = [n for n in self.state["nodes"] if self.selected(spec, n)]
        self.drop([p for n, p in pods.items() if n not in chosen])
        for node in chosen:
            if node not in pods and self.accepted(spec, node):
                self.add(owner, f"{app['metadata']['name']}-{self.state['made'] + 1}", node)
        pods = {p["node"]: p for p in self.pods(owner)}
        old = [p for p in pods.values() if p["revision"] != self.newest(owner)]
        if stuck := [p for p in old if not self.ready(p)]:
            self.drop(stuck)  # they are replaced at once, whatever the limit for missing pods says
        elif old and all(map(self.ready, pods.values())):
            self.drop([old[0]])

    def tick(self) -> None:
        """Let the controllers and the scheduler work until nothing changes any more."""
        roll: dict[str, Callable[[Obj], None]] = {
            "Deployment": self.roll_deployment,
            "StatefulSet": self.roll_stateful_set,
            "DaemonSet": self.roll_daemon_set,
        }
        for _ in range(100):
            before = json.dumps(self.state["pods"])
            for app in self.workloads():
                roll[app["kind"]](app)
            for pod in self.state["pods"]:
                if pod["node"] is None and (node := self.place(pod)):
                    pod.update(node=node, started=time.time())
            if json.dumps(self.state["pods"]) == before:
                return
        fail("stand-in: the controllers never settle")

    # ------------------------------------------------------------ the scheduler
    def selected(self, spec: Obj, node: str) -> bool:
        labels = self.state["nodes"][node]["labels"]
        if any(labels.get(k) != v for k, v in (spec.get("nodeSelector") or {}).items()):
            return False
        rules = ((spec.get("affinity") or {}).get("nodeAffinity") or {}).get(
            "requiredDuringSchedulingIgnoredDuringExecution"
        )
        terms = rules["nodeSelectorTerms"] if rules else [{}]
        return any(all(requirement(r, labels) for r in t.get("matchExpressions") or []) for t in terms)

    def accepted(self, spec: Obj, node: str) -> bool:
        taints = self.state["nodes"][node]["taints"]
        return all(tolerated(t, spec.get("tolerations") or []) for t in taints)

    def apart(self, spec: Obj, namespace: str) -> Callable[[Obj], bool]:
        """Must a pod with this spec stay away from the node of that pod?"""
        rules = ((spec.get("affinity") or {}).get("podAntiAffinity") or {}).get(
            "requiredDuringSchedulingIgnoredDuringExecution"
        ) or []
        return lambda other: (
            self.namespace(other) == namespace
            and any(
                r["topologyKey"] == HOSTNAME and matches(r["labelSelector"], self.labels(other))
                for r in rules
            )
        )

    def place(self, pod: Obj) -> str | None:
        spec, namespace = self.template(pod)["spec"], self.namespace(pod)
        asked = [
            ((c.get("resources") or {}).get("requests") or {}).get("cpu", "0") for c in spec["containers"]
        ]
        if any(not str(cpu).endswith("m") and float(cpu) > CPUS for cpu in asked):
            return None
        placed = [p for p in self.state["pods"] if p["node"] is not None]
        domains = [n for n in self.state["nodes"] if self.selected(spec, n)]
        keep_away = self.apart(spec, namespace)
        taken = {p["node"] for p in placed if keep_away(p)}
        taken |= {p["node"] for p in placed if self.apart(self.template(p)["spec"], self.namespace(p))(pod)}
        for rule in spec.get("topologySpreadConstraints") or []:
            if rule["whenUnsatisfiable"] != "DoNotSchedule" or rule["topologyKey"] != HOSTNAME or not domains:
                continue
            like = [
                p["node"]
                for p in placed
                if self.namespace(p) == namespace and matches(rule["labelSelector"], self.labels(p))
            ]
            least = min(like.count(n) for n in domains)
            taken |= {n for n in domains if like.count(n) + 1 - least > rule["maxSkew"]}
        free = [
            n
            for n in domains
            if n not in taken
            and n not in self.stopped()
            and not self.state["nodes"][n].get("cordoned")
            and self.accepted(spec, n)
        ]
        here = [p["node"] for p in placed if p["owner"] == pod["owner"]]
        return min(free, key=lambda n: (here.count(n), [p["node"] for p in placed].count(n)), default=None)

    # ------------------------------------------------------------ admission
    def backends(self, service: Obj) -> list[Obj]:
        chosen, namespace = {"matchLabels": service["spec"]["selector"]}, service["metadata"]["namespace"]
        return [
            p
            for p in self.state["pods"]
            if self.namespace(p) == namespace and self.ready(p) and matches(chosen, self.labels(p))
        ]

    def admit(self, pod: Obj, namespace: str) -> Obj | str:
        """The pod as it is stored, or why it is refused."""
        pod = copy.deepcopy(self.converted(pod))
        home = self.state["objects"].get(f"Namespace//{namespace}") or {"metadata": {}}
        labels = {**(home["metadata"].get("labels") or {}), "kubernetes.io/metadata.name": namespace}
        for config in [
            o for o in self.state["objects"].values() if o["kind"].endswith("WebhookConfiguration")
        ]:
            for hook in config["webhooks"]:
                asked = any("CREATE" in r["operations"] and "pods" in r["resources"] for r in hook["rules"])
                if not asked or not matches(hook.get("namespaceSelector") or {}, labels):
                    continue
                target = hook["clientConfig"]["service"]
                service = self.state["objects"].get(f"Service/{target['namespace']}/{target['name']}")
                if not service or not self.backends(service):
                    if hook.get("failurePolicy", "Fail") == "Ignore":
                        continue
                    return (
                        "Error from server (InternalError): Internal error occurred: failed calling webhook "
                        f'"{hook["name"]}": no endpoints available for service "{target["name"]}"'
                    )
                rule = self.world.get("admission", {}).get(config["metadata"]["name"], {})
                images = [c["image"] for c in pod["spec"]["containers"]]
                if any(re.search(rule.get("deny_image", "(?!)"), image) for image in images):
                    return (
                        f'Error from server (Forbidden): admission webhook "{hook["name"]}" '
                        f"denied the request: {rule['message']}"
                    )
                pod.setdefault("metadata", {}).setdefault("labels", {}).update(rule.get("add_labels", {}))
        return pod

    # ------------------------------------------------------------ changes
    def put(self, obj: Obj) -> None:
        self.state["objects"][key(obj)] = obj
        if obj["kind"] in WORKLOADS:
            history = self.state["revisions"].setdefault(key(obj), [])
            template = obj["spec"]["template"]
            if not history or history[-1]["template"] != template:
                number = history[-1]["number"] + 1 if history else 1
                made = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                known = [r for r in history if r["template"] == template]
                again = known[0] if known else {"set": number, "template": template, "made": made}
                history[:] = [r for r in history if r not in known]
                history.append({**again, "number": number})
        self.tick()

    def budget(self, budget: Obj) -> Obj:
        """The status of a budget."""
        namespace, spec = budget["metadata"]["namespace"], budget["spec"]
        covered = [
            a
            for a in self.workloads()
            if a["metadata"]["namespace"] == namespace
            and matches(spec.get("selector"), a["spec"]["template"]["metadata"]["labels"])
        ]
        expected = sum(a["spec"].get("replicas", 1) for a in covered)
        healthy = sum(self.ready(p) for a in covered for p in self.pods(key(a)))
        if spec.get("minAvailable") is not None:
            desired = scaled(spec["minAvailable"], expected)
        else:
            desired = max(expected - scaled(spec["maxUnavailable"], expected), 0)
        return {
            "currentHealthy": healthy,
            "desiredHealthy": desired,
            "expectedPods": expected,
            "disruptionsAllowed": max(healthy - desired, 0) if expected else 0,
        }

    def evict_one(self, node: str) -> tuple[bool, str]:
        """(is anything left to evict, why the last attempt was refused)."""
        refused, left = "", False
        for pod in [p for p in self.state["pods"] if p["node"] == node]:
            if pod["owner"].startswith("DaemonSet/"):
                continue
            left = True
            budgets = [
                o
                for o in self.state["objects"].values()
                if o["kind"] == "PodDisruptionBudget"
                and o["metadata"]["namespace"] == self.namespace(pod)
                and matches(o["spec"].get("selector"), self.labels(pod))
            ]
            if any(self.budget(b)["disruptionsAllowed"] < 1 for b in budgets):
                refused = (
                    f'error when evicting pods/"{pod["name"]}" -n "{self.namespace(pod)}" '
                    "(will retry after 5s): Cannot evict pod as it would violate "
                    "the pod's disruption budget."
                )
                continue
            self.drop([pod])
        self.tick()
        return left, refused

    # ------------------------------------------------------------ what `get` shows
    def pod_object(self, pod: Obj) -> Obj:
        template, ready = self.converted(self.template(pod)), self.ready(pod)
        kind, namespace, app = pod["owner"].split("/")
        owner = f"{app}-{pod['revision']}" if kind == "Deployment" else pod["owner"]
        controller = {"apiVersion": "apps/v1", "kind": kind, "name": app, "uid": owner}
        if kind == "Deployment":
            controller |= {"kind": "ReplicaSet", "name": owner}
        statuses, starved = [], self.starved(pod)
        for c in template["spec"]["containers"]:
            tag, _, digest = c["image"].partition("@")
            digest = digest or self.world.get("digests", {}).get(tag, "sha256:0")
            reason, last = "ImagePullBackOff", {}
            if self.crashes(pod):
                reason = "CrashLoopBackOff"
            elif c["name"] in starved:
                reason = "CrashLoopBackOff"
                last = {"lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}
            elif not starved and self.variables(pod) is None:
                reason = "CreateContainerConfigError"
            waits = None if self.starts(pod) or (starved and not last) else {"waiting": {"reason": reason}}
            image_id = f"{tag.rpartition(':')[0]}@{digest}"
            running = {"name": c["name"], "restartCount": 0, "imageID": image_id, "ready": ready and not last}
            statuses.append({**running, "state": waits or {"running": {}}, **last})
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": pod["name"],
                "namespace": namespace,
                "labels": template["metadata"]["labels"],
                "creationTimestamp": pod["made"],
                "ownerReferences": [{**controller, "controller": True}],
            },
            "spec": {**template["spec"], **({"nodeName": pod["node"]} if pod["node"] else {})},
            "status": {
                "phase": "Running" if pod["node"] and self.starts(pod) else "Pending",
                "conditions": [{"type": "Ready", "status": str(ready)}],
                "containerStatuses": statuses if pod["node"] else [],
            },
        }

    def replica_sets(self, app: Obj) -> list[Obj]:
        name = app["metadata"]["name"]
        return [
            {
                "apiVersion": "apps/v1",
                "kind": "ReplicaSet",
                "metadata": {
                    "name": f"{name}-{r['set']}",
                    "namespace": app["metadata"]["namespace"],
                    "uid": f"{name}-{r['set']}",
                    "creationTimestamp": r["made"],
                    "annotations": {REVISION: str(r["number"])},
                    "ownerReferences": [
                        {
                            "apiVersion": "apps/v1",
                            "kind": "Deployment",
                            "name": name,
                            "uid": key(app),
                            "controller": True,
                        }
                    ],
                },
                "spec": {"replicas": self.copies(app, r), "template": r["template"]},
            }
            for r in self.state["revisions"][key(app)]
        ]

    def copies(self, app: Obj, version: Obj) -> int:
        """What the ReplicaSet of a version wants."""
        have = sum(p["revision"] == version["set"] for p in self.pods(key(app)))
        newest = version["set"] == self.newest(key(app))
        return max(have, app["spec"].get("replicas", 1)) if newest else have

    def shown(self, obj: Obj) -> Obj:
        if obj["kind"] == "PodDisruptionBudget":
            return {**obj, "status": self.budget(obj)}
        if obj["kind"] == "PersistentVolumeClaim":
            return {**obj, "status": {"phase": "Bound"}}
        if obj["kind"] not in WORKLOADS:
            return obj
        pods = self.pods(key(obj))
        ready, updated = sum(map(self.ready, pods)), sum(p["revision"] == self.newest(key(obj)) for p in pods)
        status: Obj = {"observedGeneration": 1}
        if obj["kind"] == "DaemonSet":
            spec = obj["spec"]["template"]["spec"]
            want = sum(self.selected(spec, n) and self.accepted(spec, n) for n in self.state["nodes"])
            status |= {"desiredNumberScheduled": want, "numberReady": ready, "numberAvailable": ready}
            status["updatedNumberScheduled"] = updated
        else:
            status |= {"replicas": len(pods), "readyReplicas": ready, "updatedReplicas": updated}
            status["availableReplicas"] = ready
        return {**obj, "metadata": {**obj["metadata"], "uid": key(obj), "generation": 1}, "status": status}

    def everything(self) -> list[Obj]:
        out = [self.shown(o) for o in self.state["objects"].values()]
        for app in self.workloads():
            if app["kind"] == "Deployment":
                out += self.replica_sets(app)
        out += [self.pod_object(p) for p in self.state["pods"]]
        services = [o for o in self.state["objects"].values() if o["kind"] == "Service"]
        for service in [s for s in services if s["spec"].get("selector")]:
            name, namespace = service["metadata"]["name"], service["metadata"]["namespace"]
            meta = {"name": name, "namespace": namespace, "labels": {"kubernetes.io/service-name": name}}
            ends = [
                {"addresses": [str(p["id"])], "conditions": {"ready": True}} for p in self.backends(service)
            ]
            kind = {"apiVersion": "discovery.k8s.io/v1", "kind": "EndpointSlice"}
            out.append({**kind, "metadata": meta, "endpoints": ends})
        for name, node in self.state["nodes"].items():
            spec = {"taints": node["taints"], **({"unschedulable": True} if node.get("cordoned") else {})}
            info: Obj = {"nodeInfo": {"kubeletVersion": f"v{self.version}.0"}}
            info["conditions"] = [{"type": "Ready", "status": str(name not in self.stopped())}]
            meta = {"name": name, "labels": node["labels"]}
            out.append({"apiVersion": "v1", "kind": "Node", "metadata": meta, "spec": spec, "status": info})
        return out

    def settled(self, name: str) -> bool:
        obj = self.shown(self.state["objects"][name])
        status = obj["status"]
        want = status.get("desiredNumberScheduled", obj["spec"].get("replicas", 1))
        counts = [v for k, v in status.items() if k not in ("observedGeneration", "desiredNumberScheduled")]
        return all(v == want for v in counts)


@contextmanager
def opened(path: Path) -> Iterator[Cluster]:
    """The cluster, for one process at a time: the drain and the check run beside each other."""
    lock = path.with_suffix(".lock")
    for _ in range(3000):
        try:
            lock.mkdir()
            break
        except OSError:
            time.sleep(0.01)
    try:
        cluster = Cluster(path)
        cluster.tick()
        yield cluster
        cluster.save()
    finally:
        lock.rmdir()


# ---------------------------------------------------------------- the command line


def parse(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """(words, options)."""
    words, options, i = [], {}, 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("-") and "=" in arg:
            name, _, value = arg.partition("=")
            options[name] = value
        elif arg in VALUES:
            options[arg] = argv[i + 1]
            i += 1
        elif arg.startswith("-") and arg != "-":
            options[arg] = "true"
        else:
            words.append(arg)
        i += 1
    return words, options


def singular(word: str) -> str:
    """The kind that `runtimeclasses.node.k8s.io`, `pods` or `Deployment` names, in small letters."""
    name = word.split(".")[0].lower()
    return name.removesuffix("es" if name.endswith("sses") else "s") if not name.endswith("ss") else name


def raw(cluster: Cluster, path: str) -> None:
    if path == "/readyz":
        print("ok")
        return
    found = re.fullmatch(r"/api/v1/namespaces/([^/]+)/pods/http:([^/:]+):(\d+)/proxy(/.*)", path)
    if not found:
        fail(f"stand-in: not supported: --raw {path}")
    for pod in filter(cluster.ready, cluster.state["pods"]):
        if (cluster.namespace(pod), pod["name"]) == found.group(1, 2):
            for container in cluster.template(pod)["spec"]["containers"]:
                page = cluster.world.get("pages", {}).get(f"{container['name']}:{found.group(3)}")
                if page is not None and container.get("command") != ["sleep"]:
                    for name, value in (cluster.variables(pod) or {}).items():
                        page = page.replace(f"$({name})", value)
                    print(page)
                    return
    # What a real API server says about a port of a pod that nobody listens on.
    fail("Error from server (ServiceUnavailable): the server is currently unable to handle the request")


def get(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    if "--raw" in options:
        raw(cluster, options["--raw"])
        return
    kinds = {singular(w) for w in words[1].split(",")}
    namespace, output = options.get("-n"), options.get("-o", "")
    found = [
        o
        for o in cluster.everything()
        if (
            "--all-namespaces" in options
            or not namespace
            or o["kind"] in CLUSTER_WIDE
            or o["metadata"].get("namespace") == namespace
        )
        and o["kind"].lower() in kinds
        and matches_text(options.get("-l", ""), o["metadata"].get("labels") or {})
        and (len(words) < 3 or o["metadata"]["name"] == words[2])
    ]
    if len(words) > 2:
        if found:
            print(json.dumps(found[0]))
        elif "--ignore-not-found" not in options:
            fail(f'Error from server (NotFound): "{words[2]}" not found')
    elif output == "json":
        print(json.dumps({"kind": "List", "items": found}))
    elif output == "name":
        print("\n".join(f"{o['kind'].lower()}.apps/{o['metadata']['name']}" for o in found))
    elif kinds == {"node"}:
        print("\n".join(o["metadata"]["name"] for o in found))
    elif kinds == {"replicaset"}:
        for rs in (o["metadata"] for o in found):
            print(rs["name"], rs["annotations"][REVISION], rs["ownerReferences"][0]["name"], sep="\t")
    else:
        fail(f"stand-in: not supported: get {words[1:]} -o {output}")


def documents(source: str) -> list[Obj]:
    text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    return [doc for doc in yaml.safe_load_all(text) if doc]


def seconds(options: dict[str, str]) -> float:
    return float(options.get("--timeout", "60s").rstrip("s"))


def wait_for_rollout(path: Path, name: str, limit: float) -> None:
    end = time.time() + limit
    while time.time() < end:
        with opened(path) as cluster:
            if cluster.settled(name):
                return
        time.sleep(0.3)
    fail(f"error: timed out waiting for {name}")


def drain(path: Path, node: str, limit: float) -> None:
    end, refused = time.time() + limit, ""
    while True:
        with opened(path) as cluster:
            cluster.state["nodes"][node]["cordoned"] = True
            left, refused = cluster.evict_one(node)
        if not left:
            return
        if time.time() >= end:
            fail(refused or "error: the drain ran out of time")
        time.sleep(0.3)


def check_template(obj: Obj) -> None:
    """The few things in a pod template that the API server refuses here."""
    spec = ((obj.get("spec") or {}).get("template") or {}).get("spec") or {}
    for part in (spec, *(spec.get("containers") or [])):
        profile = (part.get("securityContext") or {}).get("seccompProfile") or {}
        if profile and profile.get("type") not in ("Localhost", "RuntimeDefault", "Unconfined"):
            fail(
                f'The {obj["kind"]} "{obj["metadata"]["name"]}" is invalid: '
                f'seccompProfile.type: Unsupported value: "{profile.get("type")}"'
            )
    for i, t in enumerate(spec.get("tolerations") or []):
        if t.get("operator") == "Exists" and t.get("value"):
            fail(
                f'The {obj["kind"]} "{obj["metadata"]["name"]}" is invalid: '
                f"spec.template.spec.tolerations[{i}].operator: Invalid value: "
                "value must be empty when `operator` is 'Exists'"
            )


def patch(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    from kubepulse.remediation.patched import patched_object

    if "--local" in options:  # changes a file, not the cluster
        body = json.loads(Path(options["--patch-file"]).read_text(encoding="utf-8"))
        form = {"json": "json-patch", "strategic": "strategic-merge"}[options["--type"]]
        print(json.dumps(patched_object(documents(options["-f"])[0], {"format": form, "body": body})))
        return
    asked = f"{words[1].split('.')[0]}/{options.get('-n', '')}/{words[2]}"
    name = next(k for k in cluster.state["objects"] if k.lower() == asked.lower())
    formats = {"json": "json-patch", "strategic": "strategic-merge", "merge": "strategic-merge"}
    body = json.loads(Path(options["--patch-file"]).read_text(encoding="utf-8"))
    after = patched_object(
        cluster.state["objects"][name], {"format": formats[options["--type"]], "body": body}
    )
    if after is None:
        fail("stand-in: the patch deletes the object")
    check_template(after)
    cluster.put(after)


def create(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    """`create secret` and `create namespace`, which nothing here needs, `create -f -` of a list, and
    `create -f - --dry-run=server` of one pod."""
    if words[1:2] in (["secret"], ["namespace"]):
        print(f"{words[1]}/{words[-1]} created")
        return
    if options.get("--dry-run") != "server":
        for doc in documents(options["-f"]):
            for item in doc["items"] if doc["kind"] == "List" else [doc]:
                if item["kind"] in CLUSTER_WIDE:
                    item["metadata"].pop("namespace", None)  # as the API server does
                if key(item) in cluster.state["objects"]:
                    fail(f'Error from server (AlreadyExists): "{item["metadata"]["name"]}" already exists')
                cluster.put(item)
        return
    pod = documents(options["-f"])[0]
    answer = cluster.admit(pod, pod["metadata"]["namespace"])
    if isinstance(answer, str):
        fail(answer)
    print(json.dumps(answer) if options.get("-o") == "json" else f"pod/{pod['metadata']['name']}")


def mark_nodes(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    """`taint nodes` and `label nodes`, by name or with -l: KEY[=VALUE]:EFFECT, KEY=VALUE or KEY-."""
    names, mark = words[2:-1], words[-1]
    for name, node in cluster.state["nodes"].items():
        chosen = "-l" in options and matches_text(options["-l"], node["labels"])
        if name not in names and not chosen and "--all" not in options:
            continue
        if words[0] == "taint":
            pair, _, effect = mark.rpartition(":")
            taint, _, value = pair.partition("=")
            node["taints"].append({"key": taint, "effect": effect, **({"value": value} if value else {})})
        elif mark.endswith("-"):
            node["labels"].pop(mark[:-1], None)
        else:
            node["labels"].update([mark.split("=", 1)])
    cluster.tick()


def restart(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    kind, name = words[2].split("/")
    kinds = {k.lower(): k for k in WORKLOADS}
    app = copy.deepcopy(cluster.state["objects"][f"{kinds[kind]}/{options['-n']}/{name}"])
    marks = app["spec"]["template"].setdefault("metadata", {}).setdefault("annotations", {})
    marks["kubectl.kubernetes.io/restartedAt"] = datetime.datetime.now(datetime.UTC).isoformat()
    cluster.put(app)


def execute(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    """`exec POD -- grep Seccomp: /proc/1/status`, a script that looks up the names after it, and one that
    fetches a page whose path is in a file."""
    names = [w for w in words if re.fullmatch(r"[a-z.-]+\.cluster\.local", w)]
    if names:
        print("\n".join(f"{name} {'ok' if cluster.resolves(name) else 'no'}" for name in names))
        return
    pod = next(p for p in cluster.state["pods"] if p["name"] == words[1])
    if "$(cat " in words[-1]:
        print(cluster.feed(pod, words[-1]) or "wget: server returned error: HTTP/1.1 404 Not Found")
        return
    print(f"Seccomp:\t{2 if cluster.seccomp(pod) else 0}")


def scale(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    app = copy.deepcopy(cluster.state["objects"][f"Deployment/{options['-n']}/{words[1].split('/')[1]}"])
    app["spec"]["replicas"] = int(options["--replicas"])
    cluster.put(app)


def dry_run(cluster: Cluster, doc: Obj) -> None:
    """`apply --dry-run=server --validate=strict` of a file: is its version served, are its fields known?"""
    last = cluster.world.get("served", {}).get(doc["apiVersion"], "0.0")
    if [int(n) for n in cluster.version.split(".")] > [int(n) for n in last.split(".")]:
        fail(
            f'error: resource mapping not found for name: "{doc["metadata"]["name"]}" namespace: "": '
            f'no matches for kind "{doc["kind"]}" in version "{doc["apiVersion"]}"\n'
            "ensure CRDs are installed first"
        )
    known = {"apiVersion", "kind", "metadata", *cluster.world.get("fields", {}).get(doc["kind"], [])}
    if unknown := sorted(set(doc) - known):
        fail(
            f"Error from server (BadRequest): {doc['kind']} in version "
            f'"{doc["apiVersion"].partition("/")[2]}" cannot be handled as a {doc["kind"]}: '
            f'strict decoding error: unknown field "{unknown[0]}"'
        )


def delete(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    """`delete KIND NAME` of an object without a namespace."""
    kind = singular(words[1])
    names = [k for k in cluster.state["objects"] if k.lower() == f"{kind}//{words[2]}"]
    if not names and "--ignore-not-found" not in options:
        fail(f'Error from server (NotFound): "{words[2]}" not found')
    for name in names:
        del cluster.state["objects"][name]


def set_resources(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    """`set resources deployment/NAME`, which changes every container."""
    app = copy.deepcopy(cluster.state["objects"][f"Deployment/{options['-n']}/{words[2].split('/')[1]}"])
    for c in app["spec"]["template"]["spec"]["containers"]:
        for part in ("requests", "limits"):
            pairs = [pair.split("=") for pair in options.get(f"--{part}", "").split(",") if pair]
            c.setdefault("resources", {}).setdefault(part, {}).update(pairs)
    cluster.put(app)


def change(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    if words[:2] == ["apply", "view-last-applied"]:
        kind, name = words[2].split("/")
        found = [
            o
            for o in cluster.state["objects"].values()
            if (o["kind"].lower(), o["metadata"]["name"]) == (singular(kind), name)
        ]
        if not found:
            fail(f'Error from server (NotFound): "{name}" not found')
        print(json.dumps(found[0]))
    elif words[0] == "apply" and options.get("--dry-run") == "server":
        for doc in documents(options["-f"]):
            dry_run(cluster, doc)
            print(f"{doc['kind'].lower()}/{doc['metadata']['name']}")
    elif words[0] == "delete":
        delete(cluster, words, options)
    elif words[:2] == ["set", "resources"]:
        set_resources(cluster, words, options)
    elif words[0] == "apply":
        for doc in documents(options["-f"]):
            cluster.put(doc)
            print(f"{doc['kind'].lower()}/{doc['metadata']['name']} configured")
    elif words[0] == "patch":
        patch(cluster, words, options)
    elif words[0] == "create":
        create(cluster, words, options)
    elif words[:2] == ["rollout", "undo"]:
        app = cluster.state["objects"][f"Deployment/{options['-n']}/{words[2].split('/')[1]}"]
        number = int(options["--to-revision"])
        old = next(r for r in cluster.state["revisions"][key(app)] if r["number"] == number)
        cluster.put({**app, "spec": {**app["spec"], "template": old["template"]}})
    elif words[0] == "exec":
        execute(cluster, words, options)
    elif words[0] == "scale":
        scale(cluster, words, options)
    elif words[:2] == ["rollout", "restart"]:
        restart(cluster, words, options)
    elif words[0] in ("taint", "label"):
        mark_nodes(cluster, words, options)
    elif words[0] in ("cordon", "uncordon"):
        cluster.state["nodes"][words[1]]["cordoned"] = words[0] == "cordon"
        cluster.tick()
    else:
        fail(f"stand-in: not supported: {' '.join(words)}")


def main(argv: list[str]) -> None:
    words, options = parse(argv)
    folder = Path(os.environ["STANDIN_DIR"])
    with (folder / "calls.jsonl").open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(argv) + "\n")
    if words[:1] == ["version"]:
        print("{}")
        return
    path = folder / f"{options['--context']}.json"
    if words[:2] == ["rollout", "status"]:
        kind, name = words[2].split("/")
        kinds = {k.lower(): k for k in WORKLOADS}
        wait_for_rollout(path, f"{kinds[kind.split('.')[0]]}/{options['-n']}/{name}", seconds(options))
    elif words[0] == "drain":
        drain(path, words[1], seconds(options))
    else:
        with opened(path) as cluster:
            if words[0] == "get":
                get(cluster, words, options)
            else:
                change(cluster, words, options)


if __name__ == "__main__":
    sys.stdout.reconfigure(newline="\n")  # type: ignore[union-attr]  # as kubectl prints on Windows too
    main(sys.argv[1:])
