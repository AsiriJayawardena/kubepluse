#!/usr/bin/env python3
"""Objects from `kubectl get -o json` on stdin as new objects for another cluster (stdlib only, Python 3.8+).

Left out: what a controller has made, what every namespace has by itself, and the bookkeeping of the API server.
"""

import json
import sys

OWN = ("name", "namespace", "labels", "annotations")
BOOKKEEPING = ("kubectl.kubernetes.io/last-applied-configuration", "deployment.kubernetes.io/revision",
               "deprecated.daemonset.template.generation")  # fmt: skip


def as_new(obj):
    meta = {k: v for k, v in obj["metadata"].items() if k in OWN}
    if "annotations" in meta:
        meta["annotations"] = {k: v for k, v in meta["annotations"].items() if k not in BOOKKEEPING}
    new = {k: v for k, v in obj.items() if k not in ("status", "metadata")}
    if obj["kind"] == "Service":
        new["spec"] = {k: v for k, v in obj["spec"].items() if k not in ("clusterIP", "clusterIPs")}
    return {**new, "metadata": meta}


def main():
    items = json.loads(sys.stdin.buffer.read().decode("utf-8"))["items"]
    kept = [
        as_new(i)
        for i in items
        if not i["metadata"].get("ownerReferences") and i["metadata"]["name"] != "kube-root-ca.crt"
    ]
    sys.stdout.write(json.dumps({"apiVersion": "v1", "kind": "List", "items": kept}) + "\n")


if __name__ == "__main__":
    main()
