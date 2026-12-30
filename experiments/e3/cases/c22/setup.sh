#!/usr/bin/env bash
# c22, setup: a cluster of the current version with the catalogue apps, all of them ready.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c22/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c22-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"

case_setup "$CASE_DIR" "$APP_NAMESPACE"
