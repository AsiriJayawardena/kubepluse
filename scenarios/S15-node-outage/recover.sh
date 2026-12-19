#!/usr/bin/env bash
# S15 recovery (runner step after collect-post; fault-scenario skill, "recover.sh").
# Fault run: `docker start` the stopped worker (after checking it is a node of this sandbox cluster),
# wait until it is Ready and s15-web is healthy (emits `recover`), then wait for the node_down
# incident to resolve: ground truth "resolves within incidents.resolveAfterMinutes of restore".
# The result amends the resolves_after_restore check in <run>/ground-truth.json.
# Control run: nothing to restore (control.sh uncordons the node itself).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-recover
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
RUN_DIR="$(kp_run_dir)"
if [ "${KP_MODE:-fault}" != fault ]; then
  log "control run: nothing to restore"
  exit 0
fi
kp_node_container_check "$NODE"
if ! kp_container_running "$NODE"; then
  log "starting node container $NODE"
  docker start "$NODE" >/dev/null || die "docker start $NODE failed"
fi
t_start="$(utc_now)"
node_ready() { [ "$(kc get node "$NODE" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null | tr -d '\r')" = True ]; }
if ! wait_until "$S15_NODE_READY_TIMEOUT_S" 5 node_ready; then
  kpcore amend --run-dir "$RUN_DIR" --id resolves_after_restore --status fail \
    --detail "the node was not Ready within ${S15_NODE_READY_TIMEOUT_S}s of docker start" >/dev/null
  die "$NODE not Ready within ${S15_NODE_READY_TIMEOUT_S}s"
fi
ready_at="$(kc get node "$NODE" -o jsonpath='{.status.conditions[?(@.type=="Ready")].lastTransitionTime}' | tr -d '\r')"
log "$NODE Ready since $ready_at (docker start at $t_start)"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >"$RUN_DIR/artifacts/post/verify-after-restore.json" 2>/dev/null; }
if wait_until 300 5 verify_healthy; then
  emit_event "$RUN_DIR/events.jsonl" recover "after=docker_start" "node=$NODE" "node_ready_at=$ready_at"
else
  warn "verify.sh not healthy within 300 s of the node being Ready"
fi

resolve_min="$(kp_incident_setting resolveAfterMinutes 10)"
limit=$((resolve_min * 60 + S15_RESOLVE_EXTRA_S))
log "waiting up to ${limit}s for the node_down incident to resolve (resolveAfterMinutes=$resolve_min)"
res="$(kpcore wait-resolved --run-dir "$RUN_DIR" --type node_down --entity "/Node//$NODE" --since "$ready_at" --timeout-s "$limit" 2>>"$RUN_DIR/logs/recover-wait.log" | tr -d '\r')"
printf '%s\n' "$res" >"$RUN_DIR/artifacts/post/resolve.json"
IFS="$(printf '\t')" read -r resolved after_s source <<EOF
$(printf '%s' "$res" | kp_py "$KP_JSON_PY" fields - resolved after_s source | tr -d '\r')
EOF
# Resolution needs resolveAfterMinutes of quiet after the last signal; allow one 15 s evaluation
# and the 10 s polling on top.
bound=$((resolve_min * 60 + 30))
if [ "$resolved" = true ] && awk -v a="$after_s" -v b="$bound" 'BEGIN { exit !(a != "null" && a + 0 <= b + 0) }'; then
  kpcore amend --run-dir "$RUN_DIR" --id resolves_after_restore --status pass \
    --detail "resolved ${after_s}s after the node was Ready again (bound ${bound}s = resolveAfterMinutes $resolve_min + 30 s; source $source)" \
    --value "$res" >/dev/null
  log "node_down incident resolved ${after_s}s after the node was Ready"
else
  kpcore amend --run-dir "$RUN_DIR" --id resolves_after_restore --status fail \
    --detail "resolved=$resolved after_s=$after_s (bound ${bound}s, waited up to ${limit}s; source $source)" \
    --value "${res:-null}" >/dev/null
  warn "node_down incident not resolved within the bound (resolved=$resolved after_s=$after_s)"
fi
