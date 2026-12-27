#!/usr/bin/env bash
# S1, strict check: every probe pod reaches every probe pod on another node (lib-probe.sh). A pair that fails
# is tried once more, because single requests time out on a busy machine; a pair that fails twice is broken.
# `fault_in_place` says whether the legacy label is gone, so that a run is only judged while it is.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$SCENARIO_DIR/lib-probe.sh"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S1-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s1-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# probe N: one round over all pairs; the failing ones, sorted, in $TMP/failed.N.
probe() {
  s1_probe kc "$PROBE_NAMESPACE" "$PROBE_SELECTOR" "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" "$TMP/$1"
  [ -z "$S1P_ERROR" ] || rem_result error "" "$S1P_ERROR"
  [ "$S1P_EXEC_ERRORS" -eq 0 ] || rem_result error "" "the probe could not run in $S1P_EXEC_ERRORS of $S1P_PODS pods"
  printf '%s\n' "$S1P_FAILED" | tr ',' '\n' | tr -d '"' | grep . | sort >"$TMP/failed.$1"
}

nodes="$(kc get nodes -o name 2>/dev/null | grep -c .)"
[ "$nodes" -gt 1 ] || rem_result error "" "the nodes could not be read"
labelled="$(kc get nodes -l "$MASTER_LABEL" -o name 2>/dev/null)" || rem_result error "" "the node labels could not be read"
if [ -z "$labelled" ]; then gone=true; else gone=false; fi

probe 1
retried="$(grep -c . "$TMP/failed.1")"
: >"$TMP/broken"
if [ "$retried" -gt 0 ]; then
  probe 2
  comm -12 "$TMP/failed.1" "$TMP/failed.2" >"$TMP/broken"
fi
broken="$(grep -c . "$TMP/broken")"
if [ "$broken" -gt 0 ]; then
  rem_result fail traffic_broken "$broken of $S1P_EXPECTED pairs cannot reach each other: $(head -n 3 "$TMP/broken" | tr '\n' ' ')" "fault_in_place:=$gone"
fi
if [ "$S1P_NODES" -lt "$nodes" ]; then
  rem_result fail traffic_broken "probe pods run on only $S1P_NODES of $nodes nodes" "fault_in_place:=$gone"
fi
rem_result pass "" "all $S1P_EXPECTED pairs on $nodes nodes reach each other" "retried_pairs:=$retried" "fault_in_place:=$gone"
