#!/usr/bin/env bash
# S14 verify: did an updated replica become ready? (docs/specs/scenarios.md, S14: impacted when no
# updated replica becomes ready within 120 s of the change.)
#
# The "updated" replicas are the pods of the Deployment's current ReplicaSet: the one whose
# deployment.kubernetes.io/revision matches the Deployment's. The time of the change is that
# ReplicaSet's creationTimestamp (every S14 action makes a new pod template, so a new ReplicaSet).
# Vantage point: the API server, which a bad image does not affect.
#
# Prints one JSON line {"ts","metric","value","state",...}. Exit codes: 0 healthy (an updated replica
# is ready), 10 impacted (none ready S14_READY_DEADLINE_S after the change), 11 degraded (rollout
# under way), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=updated_ready_replicas
fail() { kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"; exit 2; }

doc="$(kc -n "$S14_NAMESPACE" get deployment,replicaset -l "$S14_SELECTOR" -o json 2>/dev/null)" || fail "kubectl get deployment,replicaset failed"
printf '%s' "$doc" | kp_py -c '
import datetime, json, sys

metric, deadline, name = sys.argv[1], int(sys.argv[2]), sys.argv[3]
now = datetime.datetime.now(datetime.timezone.utc)
ts = now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)

def emit(state, value, code, **extra):
    line = {"ts": ts, "metric": metric, "value": value, "state": state}
    line.update(extra)
    print(json.dumps(line, separators=(",", ":")))
    sys.exit(code)

items = json.load(sys.stdin).get("items") or []
dep = next((i for i in items if i.get("kind") == "Deployment" and i["metadata"]["name"] == name), None)
if dep is None:
    emit("error", None, 2, error="deployment %s not found" % name)
meta, spec, status = dep["metadata"], dep.get("spec") or {}, dep.get("status") or {}
replicas = spec.get("replicas", 1)
image = (spec.get("template", {}).get("spec", {}).get("containers") or [{}])[0].get("image")
rev = (meta.get("annotations") or {}).get("deployment.kubernetes.io/revision")
if status.get("observedGeneration", 0) < meta.get("generation", 0) or rev is None:
    emit("degraded", 0, 11, reason="rollout not observed yet", image=image, replicas=replicas)
uid = meta["uid"]
current = [
    r for r in items
    if r.get("kind") == "ReplicaSet"
    and any(o.get("uid") == uid for o in r["metadata"].get("ownerReferences") or [])
    and (r["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision") == rev
]
if not current:
    emit("degraded", 0, 11, reason="no ReplicaSet for revision %s yet" % rev, image=image, replicas=replicas)
rs = current[0]
created = datetime.datetime.strptime(rs["metadata"]["creationTimestamp"].replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
age = int((now - created).total_seconds())
ready = (rs.get("status") or {}).get("readyReplicas", 0) or 0
extra = dict(replicaset=rs["metadata"]["name"], revision=rev, image=image, age_s=age, replicas=replicas,
             available=status.get("availableReplicas", 0) or 0, updated=status.get("updatedReplicas", 0) or 0)
if ready >= 1:
    emit("healthy", ready, 0, **extra)
if age >= deadline:
    emit("impacted", 0, 10, **extra)
emit("degraded", 0, 11, **extra)
' "$METRIC" "$S14_READY_DEADLINE_S" "$S14_DEPLOYMENT"
