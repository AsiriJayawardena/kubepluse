#!/usr/bin/env bash
# c05, one look at the app on the current version: exit 0 complete, 10 not, 2 when it could not be read.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c05/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c05-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"

case_rollout "$APP_NAMESPACE" "$APP" 0
