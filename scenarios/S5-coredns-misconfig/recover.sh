#!/usr/bin/env bash
# S5 recovery (runner step after collect-post; fault-scenario skill, "recover.sh").
# Fault run: put the saved Corefile back, restart CoreDNS, and wait until verify.sh is healthy
# again (emits `recover`). Control run: nothing to restore here (cleanup.sh removes the comment).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-recover
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"

RUN_DIR="$(kp_run_dir)"
if [ "${KP_MODE:-fault}" != fault ]; then
  log "control run: nothing to restore (cleanup.sh puts the saved Corefile back)"
  exit 0
fi
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s5-recover.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$RUN_DIR/artifacts/post"
s5_restore kc "$TMP" 300 || die "cannot restore the saved Corefile"
log "Corefile restored and CoreDNS restarted at $(utc_now)"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >"$RUN_DIR/artifacts/post/verify-after-recover.json" 2>/dev/null; }
if wait_until 300 10 verify_healthy; then
  emit_event "$RUN_DIR/events.jsonl" recover "after=corefile_restored"
else
  warn "verify.sh not healthy within 300 s of restoring the Corefile"
fi
