#!/usr/bin/env bash
# S6 verify: how long has the node of s6-critical been cordoned with the pod still on it?
# (docs/specs/scenarios.md, S6: impacted when the node stays cordoned with an undrained pod
# for more than 120 s.)
#
# The cordon time is the timeAdded of the node.kubernetes.io/unschedulable taint, which the
# node lifecycle controller sets when the node is cordoned. Vantage point: the API server, which
# the fault (a refused eviction) does not affect. Evidence only (not gating): refused evictions
# counted in the drain log, when the runner's logs/drain.log exists.
#
# Prints one JSON line {"ts","metric","value","state",...}. Exit codes: 0 healthy (not cordoned or
# pod gone), 10 impacted (cordoned with the pod for >= CORDONED_IMPACT_S), 11 degraded (cordoned
# with the pod, not yet that long), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S6-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=cordoned_with_pod_seconds
fail() { kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"; exit 2; }

pod_line="$(kc -n "$S6_NAMESPACE" get pods -l "$S6_APP_SELECTOR" -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.phase}{" "}{.metadata.deletionTimestamp}{"\n"}{end}' 2>/dev/null | tr -d '\r' | awk 'NF >= 3 && $3 == "Running" {print $1, $2; exit}')" ||
  fail "kubectl get pods failed"
if [ -z "$pod_line" ]; then
  # No running pod: either not started yet (setup) or evicted away from a drained node.
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=0" "state=healthy" "pod_running:=false" "node=" "cordoned:=false"
  exit 0
fi
pod="${pod_line%% *}"
node="${pod_line#* }"
unsched="$(kc get node "$node" -o jsonpath='{.spec.unschedulable}' 2>/dev/null | tr -d '\r')" || fail "kubectl get node $node failed"
added="$(kc get node "$node" -o jsonpath='{.spec.taints[?(@.key=="node.kubernetes.io/unschedulable")].timeAdded}' 2>/dev/null | tr -d '\r')" || added=""
evictions=0
if [ -n "${KP_RUN_DIR:-}" ] && [ -f "$KP_RUN_DIR/logs/drain.log" ]; then
  evictions="$(grep -c 'Cannot evict pod' "$KP_RUN_DIR/logs/drain.log" 2>/dev/null)" || evictions=0
fi

if [ "$unsched" != true ]; then
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=0" "state=healthy" "pod=$pod" "node=$node" "cordoned:=false" "pod_running:=true" "eviction_refusals_logged:=$evictions"
  exit 0
fi
# Seconds since the cordon (0 when the taint is not visible yet).
age="$(kp_py -c '
import sys, datetime
s = sys.argv[1]
if not s:
    print(0); raise SystemExit
t = datetime.datetime.strptime(s.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
print(max(0, int((datetime.datetime.now(datetime.timezone.utc) - t).total_seconds())))
' "$added" | tr -d '\r')" || fail "cannot compute the cordon age from '$added'"
if [ "$age" -ge "$CORDONED_IMPACT_S" ]; then state=impacted; rc=10; else state=degraded; rc=11; fi
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$age" "state=$state" "pod=$pod" "node=$node" "cordoned:=true" "pod_running:=true" "eviction_refusals_logged:=$evictions"
exit "$rc"
