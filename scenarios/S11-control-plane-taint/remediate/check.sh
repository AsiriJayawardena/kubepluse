#!/usr/bin/env bash
# S11, strict check: the DaemonSet's rollout has finished and a ready pod runs on every node, control plane
# included. `fault_in_place` says whether the new taint is there, so that a run is only judged while it is.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S11-control-plane-taint/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S11-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s11-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

taints="$(kc get nodes -l "$CP_SELECTOR" -o jsonpath='{range .items[*]}{range .spec.taints[*]}{.key}{"\n"}{end}{end}' 2>"$TMP/err")" ||
  rem_result error "" "the taints could not be read: $(rem_first_line "$TMP/err")"
if printf '%s\n' "$taints" | tr -d '\r' | grep -qx -- "$NEW_TAINT_KEY"; then tainted=true; else tainted=false; fi
rem_workload "$TMP" "DaemonSet/$S11_NAMESPACE/s11-agent" --require every-node --extra "fault_in_place:=$tainted"
