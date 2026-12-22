#!/usr/bin/env bash
# S8 fault (docs/specs/scenarios.md, S8): update s8-web to $S8_BAD_VERSION with its readiness probe
# on port $S8_BAD_READY_PORT, where nothing listens, so the rollout stalls. One state change (one
# kubectl apply of the Deployment), no waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/lib-s8.sh
. "$SCENARIO_DIR/lib-s8.sh"

OUT="$(kp_run_dir)/artifacts/s8-deployment-$S8_BAD_VERSION.yaml"
mkdir -p "$(dirname "$OUT")"
s8_render "$S8_BAD_VERSION" "$S8_BAD_READY_PORT" "$OUT"
log "s8-web $S8_GOOD_VERSION -> $S8_BAD_VERSION (readiness probe on $S8_BAD_READY_PORT; the container listens on $S8_PORT)"
kp_mark_fault S8
kc apply -f "$(kp_native_path "$OUT")"
