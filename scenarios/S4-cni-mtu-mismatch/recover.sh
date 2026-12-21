#!/usr/bin/env bash
# S4 recovery (runner step after collect-post; fault-scenario skill, "recover.sh").
# Fault run: remove the drop rules from the upgraded node, wait until verify.sh is healthy again
# (emits `recover`) and record the rollout's recommendation then. The rollout itself (the upgraded
# kubelet and the RolloutMonitor) is undone by cleanup.sh. Control run: nothing to restore here
# (cleanup.sh removes the counting rules).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-recover
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/lib-s4.sh
. "$SCENARIO_DIR/lib-s4.sh"

NODE="$CLUSTER_NAME-$S4_NODE_SUFFIX"
RUN_DIR="$(kp_run_dir)"
MONITOR="$(cat "$(kp_scn_cache_dir)/s4-monitor" 2>/dev/null | tr -d '\r\n')"
if [ "${KP_MODE:-fault}" != fault ]; then
  log "control run: nothing to restore (cleanup.sh removes the counting rules)"
  exit 0
fi
mkdir -p "$RUN_DIR/artifacts/post"
s4_rules_remove kp_node_exec "$NODE" || die "cannot remove the S4 rules on $NODE"
log "drop rules removed from $NODE at $(utc_now)"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >"$RUN_DIR/artifacts/post/verify-after-recover.json" 2>/dev/null; }
if wait_until 300 10 verify_healthy; then
  emit_event "$RUN_DIR/events.jsonl" recover "after=rules_removed" "node=$NODE"
else
  warn "verify.sh not healthy within 300 s of removing the rules"
fi
if [ -n "$MONITOR" ]; then
  kpruntime rollout --name "$MONITOR" >"$RUN_DIR/artifacts/post/rollout-after-recover.json" 2>/dev/null || true
fi
