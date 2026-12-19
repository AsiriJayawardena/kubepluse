#!/usr/bin/env bash
# S15 cleanup: make sure the worker is running, Ready and schedulable again (recover.sh normally did
# this already), stop the incident watcher and delete namespace s15. The cluster itself is deleted
# only when this run created it; a reused cluster such as kubepulse-default is kept.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
kpcore_watch_stop || true
if kp_cluster_created_by_run; then
  log "this run created $CLUSTER_NAME: deleting it"
  bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
  exit $?
fi

rc=0
if docker inspect "$NODE" >/dev/null 2>&1 && ! kp_container_running "$NODE"; then
  kp_node_container_check "$NODE"
  log "node container $NODE is stopped; starting it"
  docker start "$NODE" >/dev/null || rc=1
fi
node_ready() { [ "$(kc get node "$NODE" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null | tr -d '\r')" = True ]; }
wait_until "$S15_NODE_READY_TIMEOUT_S" 5 node_ready || {
  warn "$NODE not Ready within ${S15_NODE_READY_TIMEOUT_S}s"
  rc=1
}
if [ "$(kc get node "$NODE" -o jsonpath='{.spec.unschedulable}' 2>/dev/null | tr -d '\r')" = true ]; then
  kc uncordon "$NODE" || rc=1
fi
kc delete namespace "$S15_NAMESPACE" --ignore-not-found --wait=true --timeout=180s || rc=1
kc wait --for=condition=Ready nodes --all --timeout=120s >/dev/null || rc=1
log "S15 removed from $KCTX; every node Ready (cluster kept: not created by this run)"
exit "$rc"
