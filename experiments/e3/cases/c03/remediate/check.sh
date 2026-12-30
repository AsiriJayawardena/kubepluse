#!/usr/bin/env bash
# c03, strict check: the DaemonSet is complete, and a ready pod of it runs on every node. `fault_in_place` says
# whether the new taint is there, so that a run is only judged while it is.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c03/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c03-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c03-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

tainted="$(case_new_taint)"
[ -n "$tainted" ] || rem_result error "" "the taints could not be read"
rem_workload "$TMP" "DaemonSet/$APP_NAMESPACE/$APP" --require every-node --extra "fault_in_place:=$tainted"
