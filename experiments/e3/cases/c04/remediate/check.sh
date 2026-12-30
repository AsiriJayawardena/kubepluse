#!/usr/bin/env bash
# c04, strict check: the app is complete, and it runs on the control plane, where its file is. `fault_in_place`
# says whether the new taint is there, so that a run is only judged while it is.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c04/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c04-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c04-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

tainted="$(case_new_taint)"
[ -n "$tainted" ] || rem_result error "" "the taints could not be read"
rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP" --extra "fault_in_place:=$tainted" >"$TMP/line"
rc=$?
if [ "$rc" -eq 0 ] && ! case_on_control_plane "$TMP/workload.json" "Deployment/$APP_NAMESPACE/$APP"; then
  rem_result fail node_uncovered "no ready pod of $APP on the control plane" "fault_in_place:=$tainted"
fi
cat "$TMP/line"
exit "$rc"
