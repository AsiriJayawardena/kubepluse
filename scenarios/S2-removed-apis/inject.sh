#!/usr/bin/env bash
# S2 fault (docs/specs/scenarios.md, S2; equivalence in scenario.yaml): the cutover from the 1.24
# API server to the 1.25 one. From now on verify.sh asks the 1.25 cluster to accept the manifests
# (`kubectl apply --dry-run=server`), which fails for the removed API versions. Exactly one state
# change, no cluster call: the objects stay in the source cluster, where the analysis saw them.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S2-removed-apis/lib-s2.sh
. "$SCENARIO_DIR/lib-s2.sh"
KP_LOG_TAG=S2-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

printf 'target\n' >"$(s2_state_file)"
log "cutover: the manifests are now checked against the $TARGET_PROFILE API server"
