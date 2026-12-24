#!/usr/bin/env bash
# testbed/vm/cluster-init.sh [--scenario DIR]: kubeadm init and join at K8S_FROM, Calico, then the
# scenario's precondition (the hook t2_precondition in DIR/lib-t2.sh, when it exists).
# DIR defaults to scenarios/S1-reddit-rr (the S1 equivalence validation, this recipe's first use).
# UNTESTED against real VMs. Idempotent where kubeadm allows. Teardown: testbed/vm/down.sh.
#
# Azure: the API server certificate also names the control plane's public IP
# (--apiserver-cert-extra-sans), and the private kubeconfig points at https://<public IP>:6443.
# Calico uses VXLAN there (t2_calico_installation), because Azure does not carry IP-in-IP.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-init'
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)
      [ $# -ge 2 ] || die "--scenario needs a directory"
      t2_use_scenario "$2"
      shift
      ;;
    *) die "usage: cluster-init.sh [--scenario DIR]" ;;
  esac
  shift
done
[ -n "${T2_SCENARIO_DIR:-}" ] || t2_use_scenario "$KP_ROOT/scenarios/S1-reddit-rr"
load_vm_env
t2_require_provider_tools
require_cmd kubectl
require_sandbox_context "$T2_CONTEXT"
for vm in $(vm_all); do vm_exists "$vm" || die "VM $vm missing; run testbed/vm/create.sh"; done

# ------------------------------------------------------------------ kubeadm init and join
CP_IP="$(vm_ip "$VM_CP")"
[ -n "$CP_IP" ] || die "no IP for $VM_CP"
CP_PUBLIC=""
if [ "$T2_PROVIDER" = azure ]; then
  CP_PUBLIC="$(vm_public_ip "$VM_CP")"
  [ -n "$CP_PUBLIC" ] || die "no public IP for $VM_CP"
fi
if vm_sh "$VM_CP" 'test -f /etc/kubernetes/admin.conf'; then
  log "control plane already initialised"
else
  log "kubeadm init $K8S_FROM on $VM_CP ($CP_IP), pod CIDR $T2_POD_CIDR${CP_PUBLIC:+, certificate also for the public IP}"
  vm_sh "$VM_CP" "$(t2_kubeadm_init_cmd "$CP_IP" "$CP_PUBLIC")"
fi

mkdir -p "$T2_CACHE"
chmod 700 "$T2_CACHE" 2>/dev/null || true
(umask 077 && vm_sh "$VM_CP" 'cat /etc/kubernetes/admin.conf' >"$T2_KUBECONFIG.tmp")
chmod 600 "$T2_KUBECONFIG.tmp" 2>/dev/null || true
kubectl --kubeconfig "$T2_KUBECONFIG.tmp" config rename-context kubernetes-admin@kubernetes "$T2_CONTEXT" >/dev/null
if [ -n "$CP_PUBLIC" ]; then
  # kubeadm names the cluster "kubernetes" in admin.conf. The new server is never printed.
  kubectl --kubeconfig "$T2_KUBECONFIG.tmp" config set-cluster kubernetes --server "https://$CP_PUBLIC:6443" >/dev/null
fi
mv -f "$T2_KUBECONFIG.tmp" "$T2_KUBECONFIG"
log "private kubeconfig: ${T2_KUBECONFIG#"$KP_ROOT"/} (context $T2_CONTEXT; never printed)"
api_ok() { t2_kc get --raw /readyz >/dev/null 2>&1; }
wait_until 300 10 api_ok || die "the API server is not reachable through the private kubeconfig after 300 s${CP_PUBLIC:+ (Azure: is T2_ALLOW_CIDR your current public address?)}"

join_cmd=""
for vm in $VM_WORKERS; do
  if vm_sh "$vm" 'test -f /etc/kubernetes/kubelet.conf'; then
    log "$vm already joined"
    continue
  fi
  # The join command holds a bootstrap token: it is kept in this variable only, never printed.
  [ -n "$join_cmd" ] || join_cmd="$(vm_sh "$VM_CP" 'kubeadm token create --print-join-command' | tr -d '\r')"
  [ -n "$join_cmd" ] || die "kubeadm token create printed nothing"
  log "joining $vm"
  vm_sh "$vm" "$join_cmd --node-name $vm --cri-socket unix:///run/containerd/containerd.sock"
done
join_cmd=""

# ------------------------------------------------------------------ Calico
# Calico 3.30 and later ship the operator CRDs in a separate operator-crds.yaml (pinned when used).
if [ -n "$(calico_pin "operator-crds-$CALICO_VERSION.yaml")" ]; then
  crds="$(calico_release_manifest operator-crds.yaml "$CALICO_VERSION")"
  t2_kc apply --server-side --force-conflicts -f "$crds" >/dev/null
fi
manifest="$(calico_operator_manifest "$CALICO_VERSION")"
t2_kc apply --server-side --force-conflicts -f "$manifest" >/dev/null
t2_kc -n tigera-operator rollout status deploy/tigera-operator --timeout=600s
t2_kc wait --for condition=established --timeout=120s crd/installations.operator.tigera.io
INSTALLATION_SRC="$(t2_calico_installation)"
installation="$T2_CACHE/installation.yaml"
sed "s|cidr: 192.168.0.0/16|cidr: $T2_POD_CIDR|" "$INSTALLATION_SRC" >"$installation"
log "Calico $CALICO_VERSION, $(t2_cni_mode) (${INSTALLATION_SRC#"$KP_ROOT"/})"
t2_kc apply -f "$installation"
calico_ok() { [ "$(t2_kc get tigerastatus calico -o jsonpath='{.status.conditions[?(@.type=="Available")].status}' 2>/dev/null)" = True ]; }
wait_until 900 10 calico_ok || die "Calico not Available after 900s"
t2_kc wait --for=condition=Ready nodes --all --timeout=600s

# ------------------------------------------------------------------ scenario precondition
if [ -f "$T2_SCENARIO_DIR/lib-t2.sh" ]; then
  # shellcheck source=/dev/null
  . "$T2_SCENARIO_DIR/lib-t2.sh"
fi
if command -v t2_precondition >/dev/null 2>&1; then
  log "precondition of $(basename "$T2_SCENARIO_DIR")"
  t2_precondition
fi
log "Tier 2 cluster $T2_CONTEXT ready at $K8S_FROM ($(basename "$T2_SCENARIO_DIR")). Next: bash testbed/vm/upgrade.sh --scenario ${T2_SCENARIO_DIR#"$KP_ROOT"/}"
