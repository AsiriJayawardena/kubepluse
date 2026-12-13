#!/usr/bin/env bash
# S2 cleanup: delete both kind clusters, the 1.24 source and the 1.25 target (every reported run
# starts on fresh ones).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S2-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

rc=0
bash "$KP_ROOT/testbed/down.sh" "$PROFILE" || rc=1
bash "$KP_ROOT/testbed/down.sh" "$TARGET_PROFILE" || rc=1
exit "$rc"
