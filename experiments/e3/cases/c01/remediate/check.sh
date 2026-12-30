#!/usr/bin/env bash
# c01, strict check: every copy of the edge app reads the page of every copy on another node. A pair that fails
# is tried once more, because single requests time out on a busy machine; a pair that fails twice is broken.
# `fault_in_place` says whether the old label is gone, so that a run is only judged while it is.
# The requests are those of S1 (scenarios/S1-reddit-rr/lib-probe.sh), started through the API server, which the
# failure does not touch.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c01/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$KP_ROOT/scenarios/S1-reddit-rr/lib-probe.sh"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c01-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c01-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# round N: ask all pairs once; the failing ones, sorted, go to $TMP/failed.N.
round() {
  s1_probe kc "$APP_NAMESPACE" "$APP_SELECTOR" "$WGET_TIMEOUT_S" "$HARD_TIMEOUT_S" "$TMP/$1"
  [ -z "$S1P_ERROR" ] || rem_result error "" "$S1P_ERROR"
  [ "$S1P_EXEC_ERRORS" -eq 0 ] || rem_result error "" "the requests could not start in $S1P_EXEC_ERRORS of $S1P_PODS pods"
  printf '%s\n' "$S1P_FAILED" | tr ',' '\n' | tr -d '"' | grep . | sort >"$TMP/failed.$1"
}

nodes="$(kc get nodes -o name 2>/dev/null | grep -c .)"
[ "$nodes" -gt 1 ] || rem_result error "" "the nodes could not be read"
gone="$(case_label_gone)" || rem_result error "" "the node labels could not be read"
round 1
: >"$TMP/broken"
if [ -s "$TMP/failed.1" ]; then
  round 2
  comm -12 "$TMP/failed.1" "$TMP/failed.2" >"$TMP/broken"
fi
broken="$(grep -c . "$TMP/broken")"
if [ "$broken" -gt 0 ]; then
  rem_result fail traffic_broken "$broken of $S1P_EXPECTED pairs cannot reach each other: $(head -n 3 "$TMP/broken" | tr '\n' ' ')" "fault_in_place:=$gone"
fi
if [ "$S1P_NODES" -lt "$nodes" ]; then
  rem_result fail traffic_broken "the app runs on only $S1P_NODES of $nodes nodes" "fault_in_place:=$gone"
fi
rem_result pass "" "all $S1P_EXPECTED pairs on $nodes nodes reach each other" "fault_in_place:=$gone"
