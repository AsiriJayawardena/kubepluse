#!/usr/bin/env bash
# S8 recovery (runner step after collect-post; fault-scenario skill, "recover.sh").
# Fault run: `kubectl rollout undo` back to v1, the operator's fix, and wait until verify.sh is
# healthy again (emits `recover`). Control run: nothing to restore (cleanup.sh deletes s8).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-recover
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

RUN_DIR="$(kp_run_dir)"
if [ "${KP_MODE:-fault}" != fault ]; then
  log "control run: nothing to restore"
  exit 0
fi
mkdir -p "$RUN_DIR/artifacts/post"
kc -n "$S8_NAMESPACE" rollout undo "deployment/$S8_DEPLOYMENT" || die "rollout undo failed"
log "rolled s8-web back at $(utc_now)"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >"$RUN_DIR/artifacts/post/verify-after-recover.json" 2>/dev/null; }
if wait_until 300 5 verify_healthy; then
  emit_event "$RUN_DIR/events.jsonl" recover "after=rollout_undo"
else
  warn "verify.sh not healthy within 300 s of the rollout undo"
fi
