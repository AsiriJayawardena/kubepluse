#!/usr/bin/env bash
# S6 cleanup: delete the scenario's kind cluster (every reported run starts on a fresh one).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S6-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
