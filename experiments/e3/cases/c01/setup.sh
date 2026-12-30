#!/usr/bin/env bash
# c01, setup: a Calico cluster in two zones. The control-plane node, in zone a, is the route reflector, and a
# BGPPeer connects every node with it. Then the mesh between all nodes is switched off, and the edge app shows
# whether pods reach each other. The order keeps routes in place all the time.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c01/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c01-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
[ "$CNI" = calico ] || die "c01 needs a Calico profile (got $PROFILE with CNI $CNI)"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"
# shellcheck source=experiments/e3/cases/lib/calico.sh
. "$KP_ROOT/experiments/e3/cases/lib/calico.sh"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
MANIFESTS="$(kp_native_path "$CASE_DIR/manifests")"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
ensure_calicoctl "$CALICO_VERSION"
case_old_control_plane

# Zone a holds the control plane and the first worker, zone b the other workers.
first="$(rem_worker_nodes | head -n 1)"
kc label nodes --all topology.kubernetes.io/zone=b --overwrite
kc label nodes -l "$CP_LABEL" topology.kubernetes.io/zone=a --overwrite
kc label nodes "$first" topology.kubernetes.io/zone=a --overwrite

for node in $(kc get nodes -l "$CP_LABEL" -o name | tr -d '\r'); do
  case_reflector "${node#node/}" "$RR_CLUSTER_ID"
done
calicoctl_k apply -f "$MANIFESTS/10-bgppeer.yaml"
sleep 5
wait_until 120 5 case_bgp_up || die "no BGP session on some node with the new peer"
calicoctl_k apply -f "$MANIFESTS/20-bgpconfiguration.yaml"
sleep 5
wait_until 120 5 case_bgp_up || die "no BGP session on some node without the mesh"
kc apply -f "$MANIFESTS/30-edge.yaml"
kc -n "$APP_NAMESPACE" rollout status "daemonset/$APP" --timeout=300s
wait_until "$SETUP_TIMEOUT_S" 10 case_check_passes "$CASE_DIR" || {
  KP_REM_PHASE=baseline bash "$CASE_DIR/remediate/check.sh" >&2 || true
  die "pods do not reach each other after ${SETUP_TIMEOUT_S}s"
}
log "ready on $KCTX"
