#!/usr/bin/env bash
# c17, one look at the release: exit 0 complete, 10 stuck for STALL_S or longer, 11 still young, 2 when it
# could not be read. It asks the API server only, which a missing image does not affect.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c17/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c17-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"

case_rollout "$APP_NAMESPACE" "$APP" "$STALL_S"
