#!/usr/bin/env bash
# S8 control (docs/specs/scenarios.md, S8): a normal update, $S8_GOOD_VERSION -> $S8_CONTROL_VERSION,
# with the readiness probe on the right port: the same object and the same kubectl apply as the
# fault. No waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/lib-s8.sh
. "$SCENARIO_DIR/lib-s8.sh"

OUT="$(kp_run_dir)/artifacts/s8-deployment-$S8_CONTROL_VERSION.yaml"
mkdir -p "$(dirname "$OUT")"
s8_render "$S8_CONTROL_VERSION" "$S8_PORT" "$OUT"
log "s8-web $S8_GOOD_VERSION -> $S8_CONTROL_VERSION (readiness probe on $S8_PORT)"
kc apply -f "$(kp_native_path "$OUT")"
