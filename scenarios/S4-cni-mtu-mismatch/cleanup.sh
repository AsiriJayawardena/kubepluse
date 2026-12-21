#!/usr/bin/env bash
# S4 cleanup: stop the runtime watcher; then, on a reused cluster, undo everything S4 changed, in
# an order that never starts a new rollout: remove the S4 rules on every node, put the original
# kubelet back on the upgraded node (while the RolloutMonitor still watches, so the version change
# stays inside that rollout), uncordon, delete the S4 RolloutMonitors (their rollouts end Aborted,
# MonitorDeleted) and namespace s4. Idempotent. A cluster this run created is deleted instead.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/lib-s4.sh
. "$SCENARIO_DIR/lib-s4.sh"

NODE="$CLUSTER_NAME-$S4_NODE_SUFFIX"
kpruntime_watch_stop || true
if kp_cluster_created_by_run; then
  log "this run created $CLUSTER_NAME: deleting it"
  bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
  exit $?
fi

rc=0
for n in $(kind_nodes); do
  s4_rules_remove kp_node_exec "$n" || {
    warn "cannot remove the S4 rules on $n"
    rc=1
  }
done
s4_kubelet_restore kc kp_node_exec "$NODE" 300 || {
  warn "the original kubelet is not back on $NODE (kept in $S4_NODE_STATE_DIR/kubelet.orig inside the node)"
  rc=1
}
log "$NODE runs kubelet $(s4_kubelet_version kc "$NODE")"
if [ "$(kc get node "$NODE" -o jsonpath='{.spec.unschedulable}' 2>/dev/null | tr -d '\r')" = true ]; then
  kc uncordon "$NODE" || rc=1
fi
# Let core see the restored version inside the rollout before its monitor goes (one window).
w="$(kp_runtime_setting windowSeconds)"
case "$w" in '' | *[!0-9]*) w=60 ;; esac
sleep "$w"
kc delete rolloutmonitors.kubepulse.example.io -l "$S4_MONITOR_LABEL" --ignore-not-found --wait=true || rc=1
rm -f "$(kp_scn_cache_dir)/s4-monitor"
kc delete namespace "$S4_NAMESPACE" --ignore-not-found --wait=true --timeout=180s || rc=1
kc wait --for=condition=Ready nodes --all --timeout=180s >/dev/null || rc=1
log "S4 removed from $KCTX (cluster kept: not created by this run)"
exit "$rc"
