#!/usr/bin/env bash
# c07, cleanup: delete the clusters of both versions.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c07/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c07-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/target.sh
. "$KP_ROOT/experiments/e3/cases/lib/target.sh"

case_both_down
