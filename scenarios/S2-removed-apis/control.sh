#!/usr/bin/env bash
# S2 control: the same cutover as inject.sh. In a control run setup.sh applied the same objects at
# current API versions (manifests-current/), so the 1.25 API server accepts them.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S2-removed-apis/lib-s2.sh
. "$SCENARIO_DIR/lib-s2.sh"
KP_LOG_TAG=S2-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

printf 'target\n' >"$(s2_state_file)"
log "cutover: the manifests are now checked against the $TARGET_PROFILE API server"
