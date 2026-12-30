#!/usr/bin/env python3
"""Which system calls may the containers of a workload make? (stdlib only, Python 3.8+)

template               a Deployment or DaemonSet on stdin; prints a Pod made from its template
check TYPE [PROFILE]   a Pod or a list of Pods on stdin: does every container have this seccomp profile, set
                       on the container or on the pod? Prints why not. Exit 0 yes, 1 no, 2 there is no pod
"""

# ruff: noqa: UP031
# The hooks run it with the host's Python, which can be older than core's.

import json
import sys


def described(profile):
    if not profile:
        return "no profile"
    return "%s %s" % (profile.get("type"), profile.get("localhostProfile") or "")


def problems(pod, wanted):
    whole = (pod["spec"].get("securityContext") or {}).get("seccompProfile")
    for container in pod["spec"]["containers"]:
        own = (container.get("securityContext") or {}).get("seccompProfile") or whole
        if own != wanted:
            yield "container %s of %s runs with %s" % (
                container["name"],
                pod["metadata"]["name"],
                described(own).strip(),
            )


def main(argv):
    doc = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if argv == ["template"]:
        meta = dict(doc["spec"]["template"].get("metadata") or {})
        meta.update(name=doc["metadata"]["name"] + "-check", namespace=doc["metadata"]["namespace"])
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": meta, "spec": doc["spec"]["template"]["spec"]}
        sys.stdout.write(json.dumps(pod) + "\n")
        return 0
    wanted = {"type": argv[1]}
    if len(argv) > 2:
        wanted["localhostProfile"] = argv[2]
    pods = doc["items"] if doc["kind"] == "List" or doc["kind"].endswith("List") else [doc]
    found = [p for pod in pods for p in problems(pod, wanted)]
    sys.stdout.write("; ".join(found) + "\n")
    return 2 if not pods else 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
