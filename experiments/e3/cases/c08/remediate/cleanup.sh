#!/usr/bin/env bash
# c08, cleanup: delete the clusters of both versions.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c08/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c08-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/target.sh
. "$KP_ROOT/experiments/e3/cases/lib/target.sh"

case_both_down
