#!/usr/bin/env bash
# S15 setup (docs/specs/scenarios.md, S15): testbed, KubePulse ready with an agent on every node, the
# target worker running, Ready and schedulable, and Deployment s15-web (2 replicas) with one pod on
# that worker. Idempotent: it also undoes what an interrupted S15 run left (a stopped node container,
# a cordon).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
require_cmd docker
NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
RUN_DIR="$(kp_run_dir)"
mkdir -p "$RUN_DIR/artifacts"

created=false
kind_cluster_exists || created=true
if [ "$created" = false ] && docker inspect "$NODE" >/dev/null 2>&1 && ! kp_container_running "$NODE"; then
  # An interrupted run left the node stopped: start it before up.sh waits for Ready nodes.
  kp_node_container_check "$NODE"
  log "node container $NODE is stopped (an interrupted run?); starting it"
  docker start "$NODE" >/dev/null
fi
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
if [ "$created" = true ]; then kp_mark_cluster_created; fi
kp_node_container_check "$NODE"
kp_ensure_kubepulse "$created"
kpcore_token_note

if [ "$(kc get node "$NODE" -o jsonpath='{.spec.unschedulable}' | tr -d '\r')" = true ]; then
  log "$NODE is cordoned (an interrupted control run?); uncordoning it"
  kc uncordon "$NODE"
fi
# Every node needs a reporting agent: the incident rule node_down.unreachable needs the agent's
# silence, and the other nodes' canary probes are part of the ground truth.
agents_ok() {
  local want have
  want="$(kc -n "$KP_AGENT_NAMESPACE" get daemonset kubepulse-agent -o jsonpath='{.status.desiredNumberScheduled}' | tr -d '\r')"
  have="$(kc -n "$KP_AGENT_NAMESPACE" get daemonset kubepulse-agent -o jsonpath='{.status.numberReady}' | tr -d '\r')"
  [ -n "$want" ] && [ "$want" = "$have" ] && [ "$want" -ge 3 ]
}
wait_until "$SETUP_TIMEOUT_S" 5 agents_ok || die "the KubePulse agent is not ready on every node"
silent="$(kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - metrics.agents.silent "" | tr -d '\r')"
case "$silent" in 0 | 0.0) ;; *) die "core reports silent agents before the run (kubepulse_core_agents{state=silent}=$silent)" ;; esac
n="$(kp_open_incidents node_down)"
case "$n" in
  0 | 0.0) ;;
  '') die "cannot read core's open node_down incidents" ;;
  *) die "core reports $n open node_down incident(s) before the run: wait until it resolves (incidents.resolveAfterMinutes after the node is Ready)" ;;
esac

kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s15.yaml")"
kc -n "$S15_NAMESPACE" rollout status "deployment/$S15_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
# The scheduler spreads the two pods (preferred anti-affinity); make sure one is on $NODE.
on_node() {
  kc -n "$S15_NAMESPACE" get pods -l "$S15_SELECTOR" --field-selector "spec.nodeName=$NODE,status.phase=Running" \
    -o jsonpath='{.items[*].metadata.name}' | tr -d '\r'
}
attempt=0
while [ -z "$(on_node)" ]; do
  attempt=$((attempt + 1))
  [ "$attempt" -le 3 ] || die "no s15-web pod landed on $NODE after 3 restarts"
  log "no s15-web pod on $NODE; restarting the rollout (attempt $attempt)"
  kc -n "$S15_NAMESPACE" rollout restart "deployment/$S15_DEPLOYMENT"
  kc -n "$S15_NAMESPACE" rollout status "deployment/$S15_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
done
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
kp_kubepulse_images "$RUN_DIR/artifacts/kubepulse-images.tsv"
log "S15 precondition ready on $KCTX: s15-web pod $(on_node) on $NODE"
