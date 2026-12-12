#!/usr/bin/env bash
# Template control: a benign action of the same shape as inject.sh (same objects, same API calls).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/_template/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG="$SCENARIO_ID-control"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

die "template: put the control action here, using kc"
