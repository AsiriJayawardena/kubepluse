#!/usr/bin/env bash
# S8 verify: has the Deployment had fewer available replicas than desired for more than
# S8_STALL_S? (docs/specs/scenarios.md, S8)
#
# Vantage point: the API server (Deployment and ReplicaSet status). The shortfall's start is taken
# as the creation of the Deployment's newest ReplicaSet (its highest revision): a rollout that
# began at least S8_STALL_S ago and still leaves available < desired has stalled.
#
# Prints one JSON line {"ts","metric","value","state",...}; value is desired - available replicas.
# Exit codes: 0 healthy (available = desired), 10 impacted (a shortfall and the newest ReplicaSet at
# least S8_STALL_S old), 11 degraded (a shortfall during the first S8_STALL_S of a rollout),
# 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=available_replica_shortfall
fail() {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}
doc="$(kc -n "$S8_NAMESPACE" get deployment,replicaset -l "$S8_SELECTOR" -o json 2>/dev/null)" || fail "kubectl get deployment,replicaset failed"
printf '%s\n' "$doc" | kp_py -c '
import datetime, json, re, sys

metric, name, stall_s = sys.argv[1], sys.argv[2], float(sys.argv[3])
now = datetime.datetime.now(datetime.timezone.utc)
ts = now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)
items = json.load(sys.stdin).get("items") or []

def parse(v):
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", v or "")
    return datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc) if m else None

dep = next((i for i in items if i.get("kind") == "Deployment" and i["metadata"]["name"] == name), None)
if dep is None:
    print(json.dumps({"ts": ts, "metric": metric, "value": None, "state": "error", "error": "no Deployment %s" % name}))
    sys.exit(2)
uid = dep["metadata"].get("uid")
rss = [i for i in items if i.get("kind") == "ReplicaSet" and any(o.get("uid") == uid for o in i["metadata"].get("ownerReferences") or [])]
def rev(rs):
    try:
        return int((rs["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", "0"))
    except ValueError:
        return 0
newest = max(rss, key=rev) if rss else None
st = dep.get("status") or {}
desired = (dep.get("spec") or {}).get("replicas", 0)
available = st.get("availableReplicas") or 0
short = max(desired - available, 0)
created = parse((newest or {}).get("metadata", {}).get("creationTimestamp"))
age = (now - created).total_seconds() if created else None
line = {"ts": ts, "metric": metric, "value": short, "desired": desired, "available": available,
        "updated": st.get("updatedReplicas") or 0, "newest_rs": (newest or {}).get("metadata", {}).get("name"),
        "newest_rs_revision": rev(newest) if newest else None, "newest_rs_ready": ((newest or {}).get("status") or {}).get("readyReplicas") or 0,
        "newest_rs_age_s": round(age) if age is not None else None,
        "version": (((newest or {}).get("spec") or {}).get("template") or {}).get("metadata", {}).get("labels", {}).get("app.kubernetes.io/version")}
if short == 0:
    line["state"] = "healthy"; code = 0
elif age is not None and age >= stall_s:
    line["state"] = "impacted"; code = 10
else:
    line["state"] = "degraded"; code = 11
print(json.dumps(line, separators=(",", ":")))
sys.exit(code)
' "$METRIC" "$S8_DEPLOYMENT" "$S8_STALL_S"
