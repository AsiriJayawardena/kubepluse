#!/usr/bin/env python3
"""A stand-in for kubectl and one small cluster, for testbed/tests/remediate.sh (stdlib only).

The cluster has one app, Deployment shop/web. A copy is ready when its image is not `web:bad` and its
variable ACCEPTS names the cluster's current zone, so a test can break it before a fix (a bad image) or
after one (the zone changes). The state is the JSON file FAKE_STATE_DIR/<context>.json.

FAKE_REFUSE_PATCH=1 refuses every patch; a file FAKE_STATE_DIR/<context>.down makes the API server silent.
"""

import json
import os
import sys

REV = "deployment.kubernetes.io/revision"


def template(image, accepts, probe=True):
    web = {"name": "web", "image": image, "env": [{"name": "ACCEPTS", "value": accepts}]}
    if probe:
        web["readinessProbe"] = {"httpGet": {"path": "/", "port": 80}}
    return {"metadata": {"labels": {"app": "web"}}, "spec": {"containers": [web]}}


def fresh():
    first = template("web:1", "a")
    return {"zone": "a", "replicas": 2, "template": first, "revisions": [[1, first]]}


def ready(state, tpl):
    web = tpl["spec"]["containers"][0]
    return web["image"] != "web:bad" and state["zone"] in web["env"][0]["value"].split(",")


def deployment(state):
    want = state["replicas"]
    have = want if ready(state, state["template"]) else 0
    meta = {"name": "web", "namespace": "shop", "uid": "d", "generation": 1}
    status = {"observedGeneration": 1, "replicas": want, "updatedReplicas": want, "readyReplicas": have, "availableReplicas": have}
    spec = {"replicas": want, "selector": {"matchLabels": {"app": "web"}}, "template": state["template"]}
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta, "spec": spec, "status": status}


def owner(kind, name, uid):
    return [{"kind": kind, "name": name, "uid": uid, "controller": True}]


def replica_sets(state):
    out = []
    for number, tpl in state["revisions"]:
        meta = {"name": "web-%d" % number, "namespace": "shop", "uid": "r%d" % number, "annotations": {REV: str(number)}}
        meta["ownerReferences"] = owner("Deployment", "web", "d")
        out.append({"apiVersion": "apps/v1", "kind": "ReplicaSet", "metadata": meta, "spec": {"template": tpl}})
    return out


def pods(state):
    out = []
    for i in range(state["replicas"]):
        meta = {"name": "web-%d-%d" % (state["revisions"][-1][0], i), "namespace": "shop", "labels": {"app": "web"}}
        meta["ownerReferences"] = owner("ReplicaSet", "web", "r%d" % state["revisions"][-1][0])
        conditions = [{"type": "Ready", "status": str(ready(state, state["template"]))}]
        running = [{"name": "web", "restartCount": 0, "state": {"running": {}}}]
        status = {"phase": "Running", "conditions": conditions, "containerStatuses": running}
        out.append({"apiVersion": "v1", "kind": "Pod", "metadata": meta, "spec": {"nodeName": "n%d" % (i + 1)}, "status": status})
    return out


def everything(state):
    nodes = [{"apiVersion": "v1", "kind": "Node", "metadata": {"name": "n%d" % i}, "spec": {}} for i in (1, 2)]
    return {"kind": "List", "items": [deployment(state)] + replica_sets(state) + pods(state) + nodes}


def fail(text):
    sys.stderr.write(text + "\n")
    sys.exit(1)


def roll_to(state, tpl):
    if tpl == state["template"]:
        return
    state["revisions"] = [r for r in state["revisions"] if r[1] != tpl] + [[max(r[0] for r in state["revisions"]) + 1, tpl]]
    state["template"] = tpl


def json_patch(doc, ops):
    for op in ops:
        path = [p.replace("~1", "/").replace("~0", "~") for p in op["path"].split("/")[1:]]
        node = doc
        for step in path[:-1]:
            node = node[int(step)] if isinstance(node, list) else node.get(step)
            if node is None:
                fail("The request is invalid: the server rejected our request due to an error in our request")
        last = int(path[-1]) if isinstance(node, list) else path[-1]
        if op["op"] == "remove":
            del node[last]
        else:
            node[last] = op["value"]


def option(args, name):
    for i, arg in enumerate(args):
        if arg == name:
            return args[i + 1]
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


def main(args):
    if args[:1] == ["version"] or "version" in args[:3]:
        print("{}")
        return
    context = option(args, "--context")
    path = os.path.join(os.environ["FAKE_STATE_DIR"], "%s.json" % context)
    if os.path.exists(path[:-5] + ".down"):
        fail("Unable to connect to the server: dial tcp 127.0.0.1:6443: connect: connection refused")
    if "fake-create" in args:
        state = fresh()
    else:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    before = json.dumps(state)
    if "fake-create" in args:
        pass
    elif "fake-set" in args:  # fake-set zone=b, or fake-set image=web:bad
        key, value = args[args.index("fake-set") + 1].split("=")
        if key == "zone":
            state["zone"] = value
        else:
            web = state["template"]["spec"]["containers"][0]
            roll_to(state, template(value, web["env"][0]["value"], "readinessProbe" in web))
    elif "get" in args:
        what = args[args.index("get") + 1]
        if "--all-namespaces" in args:
            print(json.dumps(everything(state)))
        elif what == "replicasets.apps":
            for rs in replica_sets(state):
                print("%s\t%s\tweb" % (rs["metadata"]["name"], rs["metadata"]["annotations"][REV]))
        elif what == "Deployment.v1.apps" and args[args.index("get") + 2] == "web":
            print(json.dumps(deployment(state)))
    elif "patch" in args:
        if os.environ.get("FAKE_REFUSE_PATCH") == "1":
            fail('The Deployment "web" is invalid: spec.template: Invalid value: "x"')
        with open(option(args, "--patch-file"), encoding="utf-8") as fh:
            ops = json.load(fh)
        now = deployment(json.loads(before))
        json_patch(now, ops)
        state["replicas"] = now["spec"]["replicas"]
        roll_to(state, now["spec"]["template"])
    elif "rollout" in args and "undo" in args:
        number = int(option(args, "--to-revision"))
        roll_to(state, next(tpl for n, tpl in state["revisions"] if n == number))
    else:
        fail("fake kubectl: not supported: %s" % " ".join(args))
    if json.dumps(state) != before or "fake-create" in args:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(state, fh)


main(sys.argv[1:])
