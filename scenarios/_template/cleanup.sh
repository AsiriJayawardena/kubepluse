#!/usr/bin/env bash
# Template cleanup (optional; the runner defaults to testbed/down.sh $PROFILE).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/_template/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG="$SCENARIO_ID-cleanup"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
