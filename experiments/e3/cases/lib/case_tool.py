#!/usr/bin/env python3
"""What the hooks of the E3 cases compute from `kubectl get -o json` on stdin (stdlib only, Python 3.8+).

images [REPO:TAG@sha256:DIGEST ...]   exit 1 when a container runs another image than its pin. The pin is the
                                      digest in the pod spec, or the argument with the same repository and tag
rollout DEPLOYMENT STALL_S            is the newest version of a Deployment stuck? One JSON line; exit 0
                                      complete, 10 stuck for STALL_S or longer, 11 still young, 2 unreadable
"""

# ruff: noqa: T201, UP017, UP031
# The hooks run it with the host's Python, which can be older than core's.

import datetime
import json
import sys

REVISION = "deployment.kubernetes.io/revision"


def images(items, pins):
    """Problems with the images that the pods of `items` really run."""
    wanted = dict(pin.split("@", 1) for pin in pins)
    problems = []
    for pod in items:
        name = pod["metadata"]["name"]
        spec = {c["name"]: c["image"] for c in pod["spec"].get("containers") or []}
        for status in (pod.get("status") or {}).get("containerStatuses") or []:
            image = spec.get(status["name"], "")
            tag, _, digest = image.partition("@")
            digest = digest or wanted.get(tag, "")
            running = status.get("imageID") or ""
            if not digest:
                problems.append("%s: %s is not pinned" % (name, image))
            elif "@" not in running:
                # Some runtimes report the image's config hash instead. That says nothing about the digest.
                sys.stderr.write("%s: cannot compare %s with %s\n" % (name, running or "no image id", digest))
            elif not running.endswith("@" + digest):
                problems.append("%s: %s runs %s, pinned is %s" % (name, image, running, digest))
    return problems


def revision(rs):
    value = (rs["metadata"].get("annotations") or {}).get(REVISION, "")
    return int(value) if value.isdigit() else 0


def rollout(items, name, stall_s, now):
    """(exit code, line) for a Deployment and its ReplicaSets."""
    ts = now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)
    line = {"ts": ts, "metric": "missing_copies"}
    app = next((i for i in items if i["kind"] == "Deployment" and i["metadata"]["name"] == name), None)
    if app is None:
        line.update(value=None, state="error", error="no Deployment %s" % name)
        return 2, line
    uid = app["metadata"].get("uid")
    sets = [i for i in items if i["kind"] == "ReplicaSet"]
    owned = [i for i in sets if any(o.get("uid") == uid for o in i["metadata"].get("ownerReferences") or [])]
    status = app.get("status") or {}
    want, have = app["spec"].get("replicas", 1), status.get("availableReplicas") or 0
    observed = (status.get("observedGeneration") or 0) >= (app["metadata"].get("generation") or 0)
    missing, updated = max(want - have, 0), status.get("updatedReplicas") or 0
    line.update(value=missing, wanted=want, available=have, updated=updated)
    age = None
    if owned:
        newest = max(owned, key=revision)
        made = datetime.datetime.strptime(newest["metadata"]["creationTimestamp"], "%Y-%m-%dT%H:%M:%SZ")
        age = int((now - made.replace(tzinfo=datetime.timezone.utc)).total_seconds())
        line.update(newest=newest["metadata"]["name"], revision=revision(newest), age_s=age)
    if observed and missing == 0 and updated == want and (status.get("replicas") or 0) == want:
        line["state"] = "healthy"
        return 0, line
    if observed and age is not None and age >= stall_s:
        line["state"] = "impacted"
        return 10, line
    line["state"] = "degraded"
    return 11, line


def main(argv):
    items = json.loads(sys.stdin.buffer.read().decode("utf-8")).get("items") or []
    if argv[:1] == ["images"]:
        problems = images(items, argv[1:])
        for problem in problems:
            sys.stderr.write("case_tool: %s\n" % problem)
        return 1 if problems else 0
    if argv[:1] == ["rollout"] and len(argv) == 3:
        code, line = rollout(items, argv[1], int(argv[2]), datetime.datetime.now(datetime.timezone.utc))
        print(json.dumps(line, separators=(",", ":")))
        return code
    sys.stderr.write(__doc__ or "")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
