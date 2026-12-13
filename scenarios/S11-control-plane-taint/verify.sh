#!/usr/bin/env bash
# S11 verify (docs/specs/scenarios.md, S11): is s11-agent scheduled on every node, control plane
# included? Vantage point: the API server (scheduling does not depend on the pod network).
#
# value = nodes with a ready s11-agent pod / all nodes. Prints one JSON line.
# Exit codes: 0 healthy (every node has a ready pod), 10 impacted (a control-plane node has no pod
# and the DaemonSet rollout has settled with fewer pods wanted than nodes), 11 degraded (anything
# else below full coverage, for example a rollout in progress), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S11-control-plane-taint/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S11-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=agent_node_coverage_ratio
fail() {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}

nodes="$(kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null | tr -d '\r' | grep -v '^$')" || fail "kubectl get nodes failed"
cp_nodes="$(kc get nodes -l "$CP_SELECTOR" -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null | tr -d '\r' | grep -v '^$')" || fail "kubectl get nodes (control plane) failed"
total="$(printf '%s\n' "$nodes" | grep -c .)"
[ "$total" -gt 0 ] || fail "no nodes"

# Ready pods: the node of every Running pod that is not terminating and whose container is ready.
ready_nodes="$(kc -n "$S11_NAMESPACE" get pods -l "$S11_SELECTOR" \
  -o jsonpath='{range .items[*]}{.spec.nodeName}{"|"}{.status.phase}{"|"}{.metadata.deletionTimestamp}{"|"}{.status.containerStatuses[0].ready}{"\n"}{end}' 2>/dev/null |
  tr -d '\r' | awk -F'|' '$1 != "" && $2 == "Running" && $3 == "" && $4 == "true" {print $1}' | sort -u)" || fail "kubectl get pods failed"
covered="$(printf '%s\n' "$ready_nodes" | grep -c .)"
cp_missing=0
for n in $cp_nodes; do
  printf '%s\n' "$ready_nodes" | grep -qx -- "$n" || cp_missing=$((cp_missing + 1))
done

ds_line="$(kc -n "$S11_NAMESPACE" get ds s11-agent -o jsonpath='{.status.desiredNumberScheduled}|{.status.numberReady}|{.status.updatedNumberScheduled}|{.status.observedGeneration}|{.metadata.generation}' 2>/dev/null | tr -d '\r')" || fail "kubectl get ds failed"
IFS='|' read -r desired ready updated obs gen <<<"$ds_line"
desired="${desired:-0}"
ready="${ready:-0}"
updated="${updated:-0}"
obs="${obs:-0}"
gen="${gen:-0}"

ratio="$(awk -v o="$covered" -v t="$total" 'BEGIN { printf "%.4f", o / t }')"
if [ "$covered" -ge "$total" ]; then
  state=healthy
  rc=0
elif [ "$cp_missing" -gt 0 ] && [ "$obs" = "$gen" ] && [ "$desired" -lt "$total" ] && [ "$updated" = "$desired" ] && [ "$ready" = "$desired" ]; then
  state=impacted
  rc=10
else
  state=degraded
  rc=11
fi
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$ratio" "state=$state" \
  "nodes:=$total" "ready_pods_on_nodes:=$covered" "control_plane_without_pod:=$cp_missing" \
  "ds_desired:=$desired" "ds_ready:=$ready" "ds_updated:=$updated" "ds_settled:=$([ "$obs" = "$gen" ] && echo true || echo false)"
exit "$rc"
