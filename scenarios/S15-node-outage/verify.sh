#!/usr/bin/env bash
# S15 verify: is the worker NotReady with its pods not ready? (docs/specs/scenarios.md, S15)
#
# Vantage point: the API server, which a stopped worker does not affect. Node Ready comes from the
# node lifecycle controller (Unknown about 40 s after the kubelet stops posting status), and the
# controller then marks the node's pods Ready=False.
#
# Prints one JSON line {"ts","metric","value","state",...}; value is 1 when the node is Ready, else 0.
# Exit codes: 0 healthy (node Ready, every s15-web replica ready), 10 impacted (node not Ready and no
# s15-web pod on it ready), 11 degraded (node not Ready but its pods still marked ready, or node
# Ready with fewer ready replicas than desired, as during a drain), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=worker_node_ready
NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
fail() { kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"; exit 2; }

node_doc="$(kc get node "$NODE" -o json 2>/dev/null)" || fail "kubectl get node $NODE failed"
pods_doc="$(kc -n "$S15_NAMESPACE" get deployment,pods -l "$S15_SELECTOR" -o json 2>/dev/null)" || fail "kubectl get pods failed"
printf '%s\n%s\n' "$node_doc" "$pods_doc" | kp_py -c '
import datetime, json, sys

metric, node_name = sys.argv[1], sys.argv[2]
now = datetime.datetime.now(datetime.timezone.utc)
ts = now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)
dec = json.JSONDecoder()
text = sys.stdin.read()
node, end = dec.raw_decode(text.lstrip())
rest = text.lstrip()[end:].lstrip()
lst, _ = dec.raw_decode(rest)

def cond(obj, typ):
    for c in (obj.get("status") or {}).get("conditions") or []:
        if c.get("type") == typ:
            return c
    return {}

ready_c = cond(node, "Ready")
node_ready = ready_c.get("status") == "True"
items = lst.get("items") or []
dep = next((i for i in items if i.get("kind") == "Deployment"), {})
desired = (dep.get("spec") or {}).get("replicas", 2)
pods = [p for p in items if p.get("kind") == "Pod"]
ready_total = sum(1 for p in pods if cond(p, "Ready").get("status") == "True" and not p["metadata"].get("deletionTimestamp"))
on_node = [p for p in pods if (p.get("spec") or {}).get("nodeName") == node_name]
on_node_ready = sum(1 for p in on_node if cond(p, "Ready").get("status") == "True")
line = {"ts": ts, "metric": metric, "value": 1 if node_ready else 0,
        "node": node_name, "node_ready": ready_c.get("status"), "node_reason": ready_c.get("reason"),
        "node_ready_since": ready_c.get("lastTransitionTime"), "unschedulable": bool((node.get("spec") or {}).get("unschedulable")),
        "pods_on_node": len(on_node), "pods_on_node_ready": on_node_ready, "ready_replicas": ready_total, "desired": desired}
if not node_ready and on_node_ready == 0:
    line["state"] = "impacted"; code = 10
elif not node_ready or ready_total < desired:
    line["state"] = "degraded"; code = 11
else:
    line["state"] = "healthy"; code = 0
print(json.dumps(line, separators=(",", ":")))
sys.exit(code)
' "$METRIC" "$NODE"
