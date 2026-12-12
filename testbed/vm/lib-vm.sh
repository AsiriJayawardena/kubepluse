# shellcheck shell=bash
# testbed/vm/lib-vm.sh: helpers for the Tier 2 recipe (kubeadm on Multipass VMs).
# UNTESTED in Phase 0. Sourced by the scripts in testbed/vm/.
#
# Safety: the VM cluster's kubectl context is kubepulse-t2-<T2_NAME>. The default sandbox
# patterns (kind-kubepulse-*) do not match it, so every script that changes the cluster
# refuses to run until the USER allows it, by adding `kubepulse-t2-*` to
# .claude/sandbox-contexts or exporting KUBEPULSE_SANDBOX_CONTEXTS='kubepulse-t2-*'.
# Agents never edit .claude/sandbox-contexts.

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/lib.sh"
VM_DIR="$KP_ROOT/testbed/vm"

# load_vm_env: read vm.env and derive VM names, the context and the kubeconfig path.
load_vm_env() {
  local i
  # shellcheck source=testbed/vm/vm.env
  . "$VM_DIR/vm.env"
  case "$T2_NAME" in
    '' | -* | *[!a-z0-9-]*) die "invalid T2_NAME '$T2_NAME' (lowercase letters, digits, '-')" ;;
  esac
  case "$T2_WORKERS" in '' | *[!0-9]*) die "T2_WORKERS must be a number" ;; esac
  T2_PREFIX="kubepulse-t2-$T2_NAME"
  VM_CP="$T2_PREFIX-cp"
  VM_WORKERS=""
  i=1
  while [ "$i" -le "$T2_WORKERS" ]; do
    VM_WORKERS="$VM_WORKERS${VM_WORKERS:+ }$T2_PREFIX-w$i"
    i=$((i + 1))
  done
  T2_CONTEXT="$T2_PREFIX"
  KCTX="$T2_CONTEXT"
  T2_CACHE="$KP_ROOT/.cache/vm/$T2_PREFIX"
  T2_KUBECONFIG="$T2_CACHE/kubeconfig"
  # shellcheck disable=SC2034 # used by cluster-init.sh and upgrade.sh, which source this file
  S1_DIR="$KP_ROOT/scenarios/S1-reddit-rr"
  export KCTX
}

vm_all() { printf '%s %s\n' "$VM_CP" "$VM_WORKERS"; }

require_vm_name() {
  case "${1:-}" in
    kubepulse-t2-*) ;;
    *) die "refusing VM name '${1:-}': Tier 2 VMs are named kubepulse-t2-*" ;;
  esac
}

vm_exists() { multipass info "$1" >/dev/null 2>&1; }

# vm_sh VM SCRIPT: run SCRIPT as root inside VM.
vm_sh() {
  local vm="$1"
  shift
  require_vm_name "$vm"
  multipass exec "$vm" -- sudo bash -c "$*"
}

# vm_ip VM: first IPv4 address of VM.
vm_ip() { multipass exec "$1" -- hostname -I | tr -d '\r' | awk '{print $1}'; }

# vm_prep VM SUBCOMMAND ARGS...: run node-prep.sh (copied in by create.sh) as root with the pins.
vm_prep() {
  local vm="$1"
  shift
  require_vm_name "$vm"
  multipass exec "$vm" -- sudo env \
    "CRICTL_VERSION=$CRICTL_VERSION" "CRICTL_SHA256_AMD64=$CRICTL_SHA256_AMD64" \
    "CNI_PLUGINS_VERSION=$CNI_PLUGINS_VERSION" "CNI_PLUGINS_SHA256_AMD64=$CNI_PLUGINS_SHA256_AMD64" \
    "K8S_RELEASE_TEMPLATES=$K8S_RELEASE_TEMPLATES" "KUBELET_SERVICE_SHA256=$KUBELET_SERVICE_SHA256" \
    "KUBEADM_DROPIN_SHA256=$KUBEADM_DROPIN_SHA256" \
    bash /home/ubuntu/node-prep.sh "$@"
}

# t2_kc ARGS...: kubectl against the VM cluster through its private kubeconfig. Refuses to
# run until require_sandbox_context has accepted $T2_CONTEXT.
t2_kc() {
  [ "${_KP_SANDBOX_OK:-}" = "$T2_CONTEXT" ] || die "t2_kc: call require_sandbox_context \"\$T2_CONTEXT\" first"
  [ -s "$T2_KUBECONFIG" ] || die "t2_kc: no kubeconfig at $T2_KUBECONFIG (run cluster-init.sh)"
  kubectl --kubeconfig "$T2_KUBECONFIG" --context "$T2_CONTEXT" "$@"
}

# t2_calicoctl ARGS...: calicoctl (Kubernetes datastore) against the VM cluster.
t2_calicoctl() {
  [ "${_KP_SANDBOX_OK:-}" = "$T2_CONTEXT" ] || die "t2_calicoctl: call require_sandbox_context first"
  [ -n "${KP_CALICOCTL:-}" ] || ensure_calicoctl "$CALICO_VERSION"
  DATASTORE_TYPE=kubernetes KUBECONFIG="$T2_KUBECONFIG" "$KP_CALICOCTL" "$@"
}

# t2_bird_routes VM: number of BIRD routes in the VM's main table.
t2_bird_routes() { multipass exec "$1" -- ip route show proto bird 2>/dev/null | tr -d '\r' | grep -c . || true; }
