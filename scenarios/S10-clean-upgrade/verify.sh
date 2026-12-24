#!/usr/bin/env bash
# S10 verify (docs/specs/scenarios.md S10): is the cluster still serving during and after a clean
# upgrade? Vantage point: the API server and `kubectl exec` into the probe pods (API server ->
# kubelet), as S1. Prints one JSON line; value = the cross-node pod-to-pod HTTP success ratio.
# Exit codes: 0 healthy (ratio >= HEALTHY_MIN, every node Ready, s10-web fully available),
# 10 impacted (ratio < IMPACTED_BELOW, a node NotReady, or no s10-web replica available),
# 11 degraded (anything in between, for example a drain in progress), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S10-clean-upgrade/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S10-verify
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"
# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$S1_DIR/lib-probe.sh"

METRIC=clean_upgrade_health
fail() {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}

nodes="$(t2_kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' 2>/dev/null | tr -d '\r' | grep -v '^$')" ||
  fail "kubectl get nodes failed"
total="$(printf '%s\n' "$nodes" | grep -c .)"
not_ready="$(printf '%s\n' "$nodes" | awk '$2 != "True" {print $1}' | tr '\n' ' ')"
[ "$total" -gt 0 ] || fail "no nodes"
web="$(t2_kc -n "$S10_NAMESPACE" get deploy "$S10_DEPLOYMENT" -o jsonpath='{.spec.replicas} {.status.availableReplicas}' 2>/dev/null | tr -d '\r')" ||
  fail "kubectl get deploy failed"
desired="${web%% *}"
available="${web#* }"
case "$available" in '' | *[!0-9]*) available=0 ;; esac
case "$desired" in '' | *[!0-9]*) desired=0 ;; esac

tmp="$(mktemp -d "${TMPDIR:-/tmp}/kp-s10-probe.XXXXXX")"
s1_probe t2_kc "$PROBE_NAMESPACE" "$PROBE_SELECTOR" "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" "$tmp"
rm -rf "$tmp"
[ -z "$S1P_ERROR" ] || fail "probe: $S1P_ERROR"
ratio="$(s1_ratio "$S1P_OK" "$S1P_TOTAL")"
pstate="$(ratio_state "$ratio" "$HEALTHY_MIN" "$IMPACTED_BELOW")"

if [ "$pstate" = impacted ] || [ -n "$not_ready" ] || [ "$available" -eq 0 ]; then
  state=impacted
  rc=10
elif [ "$pstate" = degraded ] || [ "$available" -lt "$desired" ]; then
  state=degraded
  rc=11
else
  state=healthy
  rc=0
fi
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$ratio" "state=$state" \
  "probe.ok:=$S1P_OK" "probe.total:=$S1P_TOTAL" "probe.exec_errors:=$S1P_EXEC_ERRORS" "probe.failed_pairs:=[$S1P_FAILED]" \
  "nodes:=$total" "nodes_not_ready=${not_ready% }" "web.desired:=$desired" "web.available:=$available"
exit "$rc"
