#!/usr/bin/env bash
# Template fault: exactly one state change, no waiting. Pre-change-only scenarios may use a
# documented no-op instead.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/_template/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG="$SCENARIO_ID-inject"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

die "template: put the single fault command here, using kc (never bare kubectl)"
