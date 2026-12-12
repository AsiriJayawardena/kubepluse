#!/usr/bin/env bash
# testbed/vm/cluster-init.sh: kubeadm init and join at K8S_FROM, the S1 Calico configuration
# and the S1 precondition (route reflector selected by the master label, mesh off, probes).
# UNTESTED in Phase 0. Idempotent where kubeadm allows. Teardown: testbed/vm/down.sh.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-init'
load_vm_env
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$S1_DIR/scenario.env"
# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$S1_DIR/lib-probe.sh"
require_cmd multipass
require_cmd kubectl
require_sandbox_context "$T2_CONTEXT"
for vm in $(vm_all); do vm_exists "$vm" || die "VM $vm missing; run testbed/vm/create.sh"; done

# ------------------------------------------------------------------ kubeadm init and join
CP_IP="$(vm_ip "$VM_CP")"
[ -n "$CP_IP" ] || die "no IP for $VM_CP"
if vm_sh "$VM_CP" 'test -f /etc/kubernetes/admin.conf'; then
  log "control plane already initialised"
else
  log "kubeadm init $K8S_FROM on $VM_CP ($CP_IP), pod CIDR $T2_POD_CIDR"
  vm_sh "$VM_CP" "kubeadm init --kubernetes-version $K8S_FROM --pod-network-cidr $T2_POD_CIDR --apiserver-advertise-address $CP_IP --node-name $VM_CP --cri-socket unix:///run/containerd/containerd.sock"
fi

mkdir -p "$T2_CACHE"
chmod 700 "$T2_CACHE" 2>/dev/null || true
(umask 077 && multipass exec "$VM_CP" -- sudo cat /etc/kubernetes/admin.conf >"$T2_KUBECONFIG.tmp")
chmod 600 "$T2_KUBECONFIG.tmp" 2>/dev/null || true
kubectl --kubeconfig "$T2_KUBECONFIG.tmp" config rename-context kubernetes-admin@kubernetes "$T2_CONTEXT" >/dev/null
mv -f "$T2_KUBECONFIG.tmp" "$T2_KUBECONFIG"
log "private kubeconfig: ${T2_KUBECONFIG#"$KP_ROOT"/} (context $T2_CONTEXT; never printed)"

join_cmd=""
for vm in $VM_WORKERS; do
  if vm_sh "$vm" 'test -f /etc/kubernetes/kubelet.conf'; then
    log "$vm already joined"
    continue
  fi
  [ -n "$join_cmd" ] || join_cmd="$(multipass exec "$VM_CP" -- sudo kubeadm token create --print-join-command | tr -d '\r')"
  log "joining $vm"
  vm_sh "$vm" "$join_cmd --node-name $vm --cri-socket unix:///run/containerd/containerd.sock"
done

# ------------------------------------------------------------------ Calico (same as S1)
manifest="$(calico_operator_manifest "$CALICO_VERSION")"
t2_kc apply --server-side --force-conflicts -f "$manifest" >/dev/null
t2_kc -n tigera-operator rollout status deploy/tigera-operator --timeout=600s
t2_kc wait --for condition=established --timeout=120s crd/installations.operator.tigera.io
installation="$T2_CACHE/installation.yaml"
sed "s|cidr: 192.168.0.0/16|cidr: $T2_POD_CIDR|" "$KP_ROOT/testbed/assets/calico/installation-bgp-ipip.yaml" >"$installation"
t2_kc apply -f "$installation"
calico_ok() { [ "$(t2_kc get tigerastatus calico -o jsonpath='{.status.conditions[?(@.type=="Available")].status}' 2>/dev/null)" = True ]; }
wait_until 900 10 calico_ok || die "Calico not Available after 900s"
t2_kc wait --for=condition=Ready nodes --all --timeout=600s

# ------------------------------------------------------------------ S1 precondition
ensure_calicoctl "$CALICO_VERSION"
log "S1 1/4: $MASTER_LABEL on control-plane nodes (kubeadm 1.23 sets it already)"
t2_kc label nodes -l "$CP_SELECTOR" "$MASTER_LABEL=" --overwrite
log "S1 2/4: routeReflectorClusterID $RR_CLUSTER_ID on $VM_CP"
t2_calicoctl patch node "$VM_CP" --patch "{\"spec\":{\"bgp\":{\"routeReflectorClusterID\":\"$RR_CLUSTER_ID\"}}}"
log "S1 3/4: BGPPeer, then mesh off"
t2_calicoctl apply -f "$(kp_native_path "$S1_DIR/manifests/bgppeer.yaml")"
sleep 15
t2_calicoctl apply -f "$(kp_native_path "$S1_DIR/manifests/bgpconfiguration.yaml")"
log "S1 4/4: probes"
t2_kc apply -f "$(kp_native_path "$S1_DIR/manifests/probe.yaml")"
t2_kc -n "$PROBE_NAMESPACE" rollout status ds/probe --timeout=300s

probe_healthy() {
  local tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/kp-t2-probe.XXXXXX")"
  s1_probe t2_kc "$PROBE_NAMESPACE" "$PROBE_SELECTOR" "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" "$tmp"
  rm -rf "$tmp"
  [ -z "$S1P_ERROR" ] && [ "$(ratio_state "$(s1_ratio "$S1P_OK" "$S1P_TOTAL")" "$HEALTHY_MIN" "$IMPACTED_BELOW")" = healthy ]
}
wait_until 600 10 probe_healthy || die "S1 probes not healthy after 600s"
log "Tier 2 cluster $T2_CONTEXT ready at $K8S_FROM with the S1 precondition. Next: bash testbed/vm/upgrade.sh"
