#!/usr/bin/env bash
# testbed/vm/create.sh: create the Tier 2 VMs and install Kubernetes K8S_FROM binaries.
# UNTESTED in Phase 0. Idempotent: existing VMs are reused. Teardown: testbed/vm/down.sh.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-create'
load_vm_env
require_cmd multipass
# Fail fast: later steps change the cluster in context $T2_CONTEXT, which the user must allow.
require_sandbox_context "$T2_CONTEXT"

launch() { # vm cpus mem
  require_vm_name "$1"
  if vm_exists "$1"; then
    log "$1 exists; reusing it"
  else
    log "launching $1 (Ubuntu $T2_UBUNTU, $2 vCPU, $3)"
    multipass launch "$T2_UBUNTU" --name "$1" --cpus "$2" --memory "$3" --disk "$T2_DISK"
  fi
}

launch "$VM_CP" "$T2_CP_CPUS" "$T2_CP_MEM"
for vm in $VM_WORKERS; do launch "$vm" "$T2_WORKER_CPUS" "$T2_WORKER_MEM"; done

for vm in $(vm_all); do
  log "$vm: node preparation and Kubernetes $K8S_FROM binaries"
  multipass transfer "$(kp_native_path "$VM_DIR/node-prep.sh")" "$vm:/home/ubuntu/node-prep.sh"
  vm_prep "$vm" base
  vm_prep "$vm" binaries "$K8S_FROM" kubeadm kubelet kubectl
done
log "VMs ready: $(vm_all). Next: bash testbed/vm/cluster-init.sh"
