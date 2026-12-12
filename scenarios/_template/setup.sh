#!/usr/bin/env bash
# Template setup: bring up the testbed, install the precondition, wait until verify.sh is
# healthy. Must be idempotent (safe to rerun on a cluster that already has the precondition).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/_template/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG="$SCENARIO_ID-setup"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"

die "template: install the precondition here (kc apply -f \"\$(kp_native_path \"\$SCENARIO_DIR/manifests\")/...\")"

# verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
# wait_until "$SETUP_TIMEOUT_S" 10 verify_healthy || die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
