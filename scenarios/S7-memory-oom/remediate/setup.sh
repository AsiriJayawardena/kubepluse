#!/usr/bin/env bash
# S7, setup for the remediation harness: the cluster and the workload, without KubePulse. The scenario's own
# setup.sh needs KubePulse's metrics store and incident loop.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-rem-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s7.yaml")"
kc -n "$S7_NAMESPACE" rollout status "deployment/$S7_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
log "S7 is ready for a fix on $KCTX"
