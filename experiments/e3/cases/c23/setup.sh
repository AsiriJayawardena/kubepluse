#!/usr/bin/env bash
# c23, setup: a cluster of the current version with the apps of the shop floor, all of them ready.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c23/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c23-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"

case_setup "$CASE_DIR" "$APP_NAMESPACE"
