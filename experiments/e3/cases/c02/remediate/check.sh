#!/usr/bin/env bash
# c02, strict check: the DaemonSet is complete, and a ready pod of it runs on every control-plane node.
# `fault_in_place` says whether the old label is gone, so that a run is only judged while it is.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c02/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c02-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c02-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

gone="$(case_label_gone)" || rem_result error "" "the node labels could not be read"
rem_workload "$TMP" "DaemonSet/$APP_NAMESPACE/$APP" --extra "fault_in_place:=$gone" >"$TMP/line"
rc=$?
if [ "$rc" -eq 0 ] && ! case_on_control_plane "$TMP/workload.json" "DaemonSet/$APP_NAMESPACE/$APP"; then
  rem_result fail node_uncovered "no ready pod of $APP on the control plane" "fault_in_place:=$gone"
fi
cat "$TMP/line"
exit "$rc"
