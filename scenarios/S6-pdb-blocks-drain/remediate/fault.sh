#!/usr/bin/env bash
# S6, the change: every worker node is drained and comes back, one after another, as in an upgrade
# (rem_rolling_drain). inject.sh starts one drain in the background and never looks at how it ends.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S6-pdb-blocks-drain/remediate/remediate.env
. "$SCENARIO_DIR/remediate/remediate.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S6-fault
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s6-fault.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_rolling_drain "$(kp_native_path "$TMP")" "Deployment/$S6_NAMESPACE/s6-critical"
