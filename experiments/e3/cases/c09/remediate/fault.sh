#!/usr/bin/env bash
# c09, the change: every worker is drained, held as long as its upgrade would take, and comes back, one after
# another (rem_rolling_drain).
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c09/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=experiments/e3/cases/c09/remediate/remediate.env
. "$CASE_DIR/remediate/remediate.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c09-fault
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c09-fault.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_rolling_drain "$(kp_native_path "$TMP")" "Deployment/$APP_NAMESPACE/$APP"
