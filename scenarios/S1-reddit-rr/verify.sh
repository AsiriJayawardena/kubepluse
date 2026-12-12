#!/usr/bin/env bash
# S1 verify: cross-node pod-to-pod HTTP success ratio (docs/specs/scenarios.md, S1).
#
# Vantage point: every probe pod wgets every probe pod on another node, run through
# `kubectl exec` (API server -> kubelet over the node network), which keeps working while
# the fault breaks the pod network. The probe itself is s1_probe in lib-probe.sh (shared
# with the Tier 2 recipe in testbed/vm/). Each request is bounded by PROBE_WGET_TIMEOUT_S
# (wget -T) and PROBE_HARD_TIMEOUT_S (busybox timeout).
#
# Prints one JSON line {"ts","metric","value","state",...}. Exit codes: 0 healthy
# (>= HEALTHY_MIN), 10 impacted (< IMPACTED_BELOW), 11 degraded, 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$SCENARIO_DIR/lib-probe.sh"
KP_LOG_TAG=S1-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=cross_node_http_success_ratio
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kp-s1-verify.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

s1_probe kc "$PROBE_NAMESPACE" "$PROBE_SELECTOR" "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" "$TMP_DIR"
if [ -n "$S1P_ERROR" ]; then
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$S1P_ERROR"
  exit 2
fi

ratio="$(s1_ratio "$S1P_OK" "$S1P_TOTAL")"
state="$(ratio_state "$ratio" "$HEALTHY_MIN" "$IMPACTED_BELOW")"
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$ratio" "state=$state" \
  "ok:=$S1P_OK" "total:=$S1P_TOTAL" "pairs_expected:=$S1P_EXPECTED" "exec_errors:=$S1P_EXEC_ERRORS" \
  "pods_running:=$S1P_PODS" "nodes:=$S1P_NODES" "failed_pairs:=[$S1P_FAILED]"
case "$state" in
  healthy) exit 0 ;;
  impacted) exit 10 ;;
  *) exit 11 ;;
esac
