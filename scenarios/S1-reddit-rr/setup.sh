#!/usr/bin/env bash
# S1 setup (docs/specs/scenarios.md, S1): testbed, route-reflector precondition, probes.
# Idempotent: rerunning on a cluster that already has the precondition changes nothing.
# The order keeps routes in place throughout: label, RR cluster ID, BGPPeer, then mesh off.
# The live variant (S1_LIVE=1, lib-live.sh) then installs KubePulse, warms it up and starts watching.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
[ "$CNI" = calico ] || die "S1 needs a Calico profile (got PROFILE=$PROFILE, CNI=$CNI)"
MANIFESTS="$(kp_native_path "$SCENARIO_DIR/manifests")"
if [ "$S1_LIVE" = 1 ]; then
  # shellcheck source=scenarios/S1-reddit-rr/lib-live.sh
  . "$SCENARIO_DIR/lib-live.sh"
  # The upgrade cannot be repeated on a cluster that already had it.
  if kind_cluster_exists; then die "the live variant needs a fresh cluster; $CLUSTER_NAME exists"; fi
fi

# ------------------------------------------------------------------ 0. testbed
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
ensure_calicoctl "$CALICO_VERSION"

cp_nodes="$(kc get nodes -l "$CP_SELECTOR" -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | tr -d '\r')"
[ -n "$cp_nodes" ] || die "no nodes match $CP_SELECTOR"

# ------------------------------------------------------------------ 1. legacy label
log "1/5 label control-plane nodes $MASTER_LABEL=\"\" (kubeadm 1.23 already sets it)"
kc label nodes -l "$CP_SELECTOR" "$MASTER_LABEL=" --overwrite

# ------------------------------------------------------------------ 2. route reflector
calico_node_registered() { calicoctl_k get node "$1" -o yaml 2>/dev/null | grep -q 'ipv4Address'; }
rr_cluster_id_set() { calicoctl_k get node "$1" -o yaml 2>/dev/null | grep -q "routeReflectorClusterID: $RR_CLUSTER_ID"; }
for n in $cp_nodes; do
  log "2/5 routeReflectorClusterID $RR_CLUSTER_ID on Calico node $n"
  wait_until 300 5 calico_node_registered "$n" || die "Calico node $n has no BGP address after 300s"
  if ! rr_cluster_id_set "$n"; then
    calicoctl_k patch node "$n" --patch "{\"spec\":{\"bgp\":{\"routeReflectorClusterID\":\"$RR_CLUSTER_ID\"}}}"
  fi
  rr_cluster_id_set "$n" || die "routeReflectorClusterID not set on $n"
done

# ------------------------------------------------------------------ 3. peering, then mesh off
# bgp_sessions_up: every calico-node has at least one Established BGP session.
bgp_sessions_up() {
  local pods p n
  pods="$(kc -n calico-system get pods -l k8s-app=calico-node -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null | tr -d '\r')" || return 1
  [ -n "$pods" ] || return 1
  for p in $pods; do
    n="$(kc -n calico-system exec "$p" -c calico-node -- birdcl -s /var/run/calico/bird.ctl show protocols 2>/dev/null | grep -c Established)" || n=0
    [ "${n:-0}" -ge 1 ] || return 1
  done
}

log "3/5 apply BGPPeer peer-with-route-reflectors"
calicoctl_k apply -f "$MANIFESTS/bgppeer.yaml"
sleep 5
wait_until 120 5 bgp_sessions_up || warn "could not confirm Established BGP sessions on every node (birdcl); continuing"
log "3/5 apply BGPConfiguration default (node-to-node mesh off)"
calicoctl_k apply -f "$MANIFESTS/bgpconfiguration.yaml"
sleep 5
wait_until 120 5 bgp_sessions_up || warn "could not confirm Established BGP sessions after disabling the mesh; verify.sh decides"

# ------------------------------------------------------------------ 4. probes
log "4/5 probe DaemonSet in namespace $PROBE_NAMESPACE"
kc apply -f "$MANIFESTS/probe.yaml"
kc -n "$PROBE_NAMESPACE" rollout status ds/probe --timeout=300s

# ------------------------------------------------------------------ 5. healthy
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
log "5/5 waiting up to ${SETUP_TIMEOUT_S}s for verify.sh to report healthy"
if ! wait_until "$SETUP_TIMEOUT_S" 10 verify_healthy; then
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
fi
log "S1 precondition ready on $KCTX"
[ "$S1_LIVE" = 1 ] || exit 0

# ------------------------------------------------------------------ live variant
kpcore_token_note
CP_NODE="$(s1_cp_node)"
s1_live_prepare "$CP_NODE" || die "cannot prepare kubeadm $S1_K8S_TO and its images on $CP_NODE"
kp_ensure_kubepulse true # installs from the working tree, then warms up for KP_WARMUP_S
s1_live_watch "$CP_NODE"
wait_until "$SETUP_TIMEOUT_S" 10 verify_healthy || die "the probes are not healthy before the upgrade"
log "S1 live ready on $KCTX: the runner starts steps.sh, then the action at $ACTION_ON_EVENT"
