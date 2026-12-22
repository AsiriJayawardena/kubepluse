#!/usr/bin/env bash
# S7 recovery (runner step after collect-post; fault-scenario skill, "recover.sh").
# Fault run: set the memory target back to $S7_HEALTHY_MIB MiB and wait until verify.sh is healthy
# (the container leaves its back-off, holds the smaller target, and its last OOM is older than
# S7_OOM_RECENT_S); emits `recover`. Control run: nothing to restore (cleanup.sh deletes s7).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-recover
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
kc -n "$S7_NAMESPACE" patch configmap "$S7_CONFIGMAP" --type merge -p "{\"data\":{\"target_mib\":\"$S7_HEALTHY_MIB\"}}" ||
  die "cannot set target_mib back"
log "target_mib back to $S7_HEALTHY_MIB at $(utc_now)"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >"$RUN_DIR/artifacts/post/verify-after-recover.json" 2>/dev/null; }
if wait_until "$S7_RECOVER_TIMEOUT_S" 10 verify_healthy; then
  emit_event "$RUN_DIR/events.jsonl" recover "after=target_restored"
else
  warn "verify.sh not healthy within ${S7_RECOVER_TIMEOUT_S}s of setting the target back"
fi
