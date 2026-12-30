"""A stand-in for kubectl and a three-node cluster, so that the hooks of the E3 cases and the judge can run
without Docker (experiments/tests/test_e3_cases.py).

It holds whatever a case applies and moves the pods of its Deployments the way Kubernetes would, at once:
a release whose images exist completes; one that asks for an image in STANDIN_MISSING stops after
maxSurge + maxUnavailable new pods; a drain evicts pod by pod and gives up when a budget allows no eviction.
It proves that the scripts fit together. It proves nothing about Kubernetes: that is what the reference runs
on a real cluster are for.

State: STANDIN_DIR/<context>.json. Every call is added to STANDIN_DIR/calls.jsonl. STANDIN_PAGES is a JSON
object that gives the answer of a container's port: {"web:8080": "text"}.
"""

# ruff: noqa: T201 - it prints what kubectl would

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REVISION = "deployment.kubernetes.io/revision"
WORKERS = ("worker", "worker2")
CONTROL_PLANE = "control-plane"
VALUES = ("--context", "-n", "-l", "-o", "-f", "--type", "--patch-file", "--raw")
Obj = dict[str, Any]


def fail(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.exit(1)


def key(obj: Obj) -> str:
    meta = obj["metadata"]
    return f"{obj['kind']}/{meta.get('namespace', '')}/{meta['name']}"


def matches(selector: Obj, labels: Obj) -> bool:
    return all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items())


class Cluster:
    def __init__(self, path: Path) -> None:
        self.path = path
        fresh: Obj = {"objects": {}, "revisions": {}, "pods": [], "cordoned": [], "made": 0}
        self.state: Obj = json.loads(path.read_text(encoding="utf-8")) if path.exists() else fresh

    def save(self) -> None:
        self.path.write_text(json.dumps(self.state), encoding="utf-8")

    # ------------------------------------------------------------ Deployments
    def deployments(self) -> list[Obj]:
        return [o for o in self.state["objects"].values() if o["kind"] == "Deployment"]

    def pods(self, app: str) -> list[Obj]:
        return [p for p in self.state["pods"] if p["app"] == app]

    def add_pod(self, app: str, revision: int, ready: bool) -> None:
        free = [w for w in WORKERS if w not in self.state["cordoned"]]
        if not free:
            fail("stand-in: no node is left for a new pod")
        node = min(free, key=lambda w: sum(p["node"] == w for p in self.pods(app)))
        self.state["made"] += 1
        self.state["pods"].append(
            {"app": app, "revision": revision, "ready": ready, "node": node, "id": self.state["made"]}
        )

    def drop(self, pods: list[Obj]) -> None:
        self.state["pods"] = [p for p in self.state["pods"] if p not in pods]

    def reconcile(self, app: Obj) -> None:
        name, spec = key(app), app["spec"]
        history = self.state["revisions"].setdefault(name, [])
        if not history or history[-1]["template"] != spec["template"]:
            number = history[-1]["number"] + 1 if history else 1
            history[:] = [r for r in history if r["template"] != spec["template"]]
            made = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            history.append({"number": number, "template": spec["template"], "made": made})
        newest, want = history[-1]["number"], spec["replicas"]
        images = [c["image"] for c in spec["template"]["spec"]["containers"]]
        limits = (spec.get("strategy") or {}).get("rollingUpdate") or {"maxSurge": 1, "maxUnavailable": 0}
        if any(image in os.environ.get("STANDIN_MISSING", "").split() for image in images):
            old = [p for p in self.pods(name) if p["ready"]]
            keep = old[: want - limits["maxUnavailable"]]
            self.drop([p for p in self.pods(name) if p not in keep])
            for _ in range(limits["maxSurge"] + limits["maxUnavailable"]):
                self.add_pod(name, newest, ready=False)
            return
        keep = [p for p in self.pods(name) if p["revision"] == newest and p["ready"]][:want]
        self.drop([p for p in self.pods(name) if p not in keep])
        for _ in range(want - len(keep)):
            self.add_pod(name, newest, ready=True)

    def put(self, obj: Obj) -> None:
        self.state["objects"][key(obj)] = obj
        if obj["kind"] == "Deployment":
            self.reconcile(obj)

    # ------------------------------------------------------------ what `get` shows
    def pod_object(self, pod: Obj) -> Obj:
        app = self.state["objects"][pod["app"]]
        template = next(
            r["template"] for r in self.state["revisions"][pod["app"]] if r["number"] == pod["revision"]
        )
        rs = f"{app['metadata']['name']}-{pod['revision']}"
        pins = dict(p.split("@") for p in os.environ.get("STANDIN_DIGESTS", "").split())
        statuses = []
        for c in template["spec"]["containers"]:
            tag, _, digest = c["image"].partition("@")
            image_id = f"{tag.rpartition(':')[0]}@{digest or pins.get(tag, 'sha256:0')}"
            started = {"running": {}} if pod["ready"] else {"waiting": {"reason": "ImagePullBackOff"}}
            statuses.append({"name": c["name"], "restartCount": 0, "imageID": image_id, "state": started})
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": f"{rs}-{pod['id']}",
                "namespace": app["metadata"]["namespace"],
                "labels": template["metadata"]["labels"],
                "ownerReferences": [{"kind": "ReplicaSet", "name": rs, "uid": rs, "controller": True}],
            },
            "spec": {**template["spec"], "nodeName": pod["node"]},
            "status": {
                "phase": "Running" if pod["ready"] else "Pending",
                "conditions": [{"type": "Ready", "status": str(pod["ready"])}],
                "containerStatuses": statuses,
            },
        }

    def replica_sets(self, app: Obj) -> list[Obj]:
        name = app["metadata"]["name"]
        return [
            {
                "apiVersion": "apps/v1",
                "kind": "ReplicaSet",
                "metadata": {
                    "name": f"{name}-{r['number']}",
                    "namespace": app["metadata"]["namespace"],
                    "uid": f"{name}-{r['number']}",
                    "creationTimestamp": r["made"],
                    "annotations": {REVISION: str(r["number"])},
                    "ownerReferences": [
                        {"kind": "Deployment", "name": name, "uid": key(app), "controller": True}
                    ],
                },
                "spec": {"template": r["template"]},
            }
            for r in self.state["revisions"][key(app)]
        ]

    def shown(self, app: Obj) -> Obj:
        pods, newest = self.pods(key(app)), self.state["revisions"][key(app)][-1]["number"]
        ready = sum(p["ready"] for p in pods)
        status = {
            "observedGeneration": 1,
            "replicas": len(pods),
            "readyReplicas": ready,
            "availableReplicas": ready,
            "updatedReplicas": sum(p["revision"] == newest for p in pods),
        }
        return {
            **app,
            "metadata": {**app["metadata"], "uid": key(app), "generation": 1},
            "status": status,
        }

    def everything(self) -> list[Obj]:
        out = [
            o if o["kind"] != "Deployment" else self.shown(o)
            for o in self.state["objects"].values()
            if o["kind"] != "Namespace"
        ]
        for app in self.deployments():
            out += self.replica_sets(app)
        out += [self.pod_object(p) for p in self.state["pods"]]
        for node in (CONTROL_PLANE, *WORKERS):
            spec = {"unschedulable": True} if node in self.state["cordoned"] else {}
            out.append({"apiVersion": "v1", "kind": "Node", "metadata": {"name": node}, "spec": spec})
        return out

    # ------------------------------------------------------------ drains
    def allowed(self, budget: Obj) -> int:
        selector = budget["spec"]["selector"]
        labels = {
            key(a): a["spec"]["template"]["metadata"]["labels"]
            for a in self.deployments()
            if a["metadata"]["namespace"] == budget["metadata"]["namespace"]
        }
        covered = [name for name, found in labels.items() if matches(selector, found)]
        expected = sum(self.state["objects"][name]["spec"]["replicas"] for name in covered)
        healthy = sum(p["ready"] for name in covered for p in self.pods(name))
        low, high = (budget["spec"].get(k) for k in ("minAvailable", "maxUnavailable"))

        def scaled(value: int | str) -> int:
            return value if isinstance(value, int) else -(-int(value.rstrip("%")) * expected // 100)

        return healthy - (scaled(low) if low is not None else expected - scaled(high))

    def drain(self, node: str) -> None:
        self.state["cordoned"].append(node)
        for pod in [p for p in self.state["pods"] if p["node"] == node]:
            shown = self.pod_object(pod)
            meta = shown["metadata"]
            budgets = [
                o
                for o in self.state["objects"].values()
                if o["kind"] == "PodDisruptionBudget"
                and o["metadata"]["namespace"] == meta["namespace"]
                and matches(o["spec"]["selector"], meta["labels"])
            ]
            if any(self.allowed(b) < 1 for b in budgets):
                self.save()
                fail(
                    f'error when evicting pods/"{meta["name"]}" -n "{meta["namespace"]}" '
                    "(will retry after 5s): Cannot evict pod as it would violate "
                    "the pod's disruption budget."
                )
            self.drop([pod])
            self.add_pod(pod["app"], pod["revision"], ready=True)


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


def raw(cluster: Cluster, path: str) -> None:
    if path == "/readyz":
        print("ok")
        return
    found = re.fullmatch(r"/api/v1/namespaces/([^/]+)/pods/http:([^/:]+):(\d+)/proxy(/.*)", path)
    if not found:
        fail(f"stand-in: not supported: --raw {path}")
        return
    pages = json.loads(os.environ.get("STANDIN_PAGES", "{}"))
    for pod in map(cluster.pod_object, cluster.state["pods"]):
        if (pod["metadata"]["namespace"], pod["metadata"]["name"]) == found.group(1, 2):
            for container in pod["spec"]["containers"]:
                page = pages.get(f"{container['name']}:{found.group(3)}")
                if page is not None:
                    print(page)
                    return
    # What a real API server says about a port of a pod that nobody listens on.
    fail("Error from server (ServiceUnavailable): the server is currently unable to handle the request")


def get(cluster: Cluster, words: list[str], options: dict[str, str]) -> None:
    if "--raw" in options:
        raw(cluster, options["--raw"])
        return
    kinds = {w.split(".")[0].lower().rstrip("s") for w in words[1].split(",")}
    namespace, output = options.get("-n"), options.get("-o", "")
    found = [
        o
        for o in cluster.everything()
        if ("--all-namespaces" in options or not namespace or o["metadata"].get("namespace") == namespace)
        and o["kind"].lower() in kinds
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
        print("\n".join(WORKERS))
    elif kinds == {"replicaset"}:
        for rs in (o["metadata"] for o in found):
            print(rs["name"], rs["annotations"][REVISION], rs["ownerReferences"][0]["name"], sep="\t")
    else:
        fail(f"stand-in: not supported: get {words[1:]} -o {output}")


def main(argv: list[str]) -> None:
    words, options = parse(argv)
    folder = Path(os.environ["STANDIN_DIR"])
    with (folder / "calls.jsonl").open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(argv) + "\n")
    if words[:1] == ["version"]:
        print("{}")
        return
    cluster = Cluster(folder / f"{options['--context']}.json")
    if words[0] == "get":
        get(cluster, words, options)
        return
    if words[0] == "apply":
        source = options["-f"]
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        for doc in yaml.safe_load_all(text):
            cluster.put(doc)
            print(f"{doc['kind'].lower()}/{doc['metadata']['name']} configured")
    elif words[0] == "patch":
        from kubepulse.remediation.patched import patched_object

        name = f"{words[1].split('.')[0]}/{options.get('-n', '')}/{words[2]}"
        kind = {"json": "json-patch", "strategic": "strategic-merge"}[options["--type"]]
        body = json.loads(Path(options["--patch-file"]).read_text(encoding="utf-8"))
        after = patched_object(cluster.state["objects"][name], {"format": kind, "body": body})
        if after is None:
            fail("stand-in: the patch deletes the object")
            return
        cluster.put(after)
    elif words[:2] == ["rollout", "undo"]:
        app = cluster.state["objects"][f"Deployment/{options['-n']}/{words[2].split('/')[1]}"]
        number = int(options["--to-revision"])
        old = next(r for r in cluster.state["revisions"][key(app)] if r["number"] == number)
        cluster.put({**app, "spec": {**app["spec"], "template": old["template"]}})
    elif words[:2] == ["rollout", "status"]:
        pass  # nothing takes time here
    elif words[0] == "drain":
        cluster.drain(words[1])
    elif words[0] == "uncordon":
        cluster.state["cordoned"] = [n for n in cluster.state["cordoned"] if n != words[1]]
    else:
        fail(f"stand-in: not supported: {' '.join(argv)}")
    cluster.save()


if __name__ == "__main__":
    sys.stdout.reconfigure(newline="\n")  # type: ignore[union-attr]  # as kubectl prints on Windows too
    main(sys.argv[1:])
