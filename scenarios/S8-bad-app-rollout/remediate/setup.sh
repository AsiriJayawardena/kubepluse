#!/usr/bin/env bash
# S8, setup for the remediation harness: the cluster and version v1 of the app, without KubePulse. The
# scenario's own setup.sh needs KubePulse's incident loop.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-rem-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/lib-s8.sh
. "$SCENARIO_DIR/lib-s8.sh"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
OUT="$(kp_run_dir)/artifacts/s8-deployment-$S8_GOOD_VERSION.yaml"
mkdir -p "$(dirname "$OUT")"
s8_render "$S8_GOOD_VERSION" "$S8_PORT" "$OUT"
kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s8-base.yaml")"
kc apply -f "$(kp_native_path "$OUT")"
kc -n "$S8_NAMESPACE" rollout status "deployment/$S8_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
log "S8 is ready for a fix on $KCTX"
