#!/usr/bin/env bash
# c20, setup: a cluster of the current version with the data platform, all of its apps ready.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c20/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c20-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"

case_setup "$CASE_DIR" "$APP_NAMESPACE"
