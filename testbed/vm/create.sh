#!/usr/bin/env bash
# testbed/vm/create.sh [--scenario DIR]: create the Tier 2 VMs and install the Kubernetes K8S_FROM
# binaries. UNTESTED against real VMs. Idempotent: existing VMs are reused.
# Teardown: testbed/vm/down.sh with the same --scenario and T2_* settings.
#
# Order (the teardown command always comes first):
#   1. static checks; nothing is created (Azure: T2_ALLOW_CIDR, the pinned image, `az login` done)
#   2. the exact teardown command is written to $T2_RUN_DIR/teardown.txt (default
#      results/tier2/_vm/<prefix>/teardown.txt) and printed
#   3. Azure only: SSH key, resource group (tags purpose and expires), budget, NSG, VNet
#   4. the VMs (Azure: public IP and daily auto-shutdown each), then node-prep.sh base and the
#      K8S_FROM kubeadm, kubelet and kubectl binaries on each
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-create'
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)
      [ $# -ge 2 ] || die "--scenario needs a directory"
      t2_use_scenario "$2"
      shift
      ;;
    *) die "usage: create.sh [--scenario DIR]" ;;
  esac
  shift
done
load_vm_env
t2_require_provider_tools
# Fail fast: later steps change the cluster in context $T2_CONTEXT, which the user must allow.
require_sandbox_context "$T2_CONTEXT"
log "Tier 2 on $T2_PROVIDER: $(vm_all) at $K8S_FROM"

t2_check_provider_config
t2_write_teardown "${T2_RUN_DIR:-}"
t2_provider_prepare

vm_launch_if_missing "$VM_CP" cp
for vm in $VM_WORKERS; do vm_launch_if_missing "$vm" worker; done

for vm in $(vm_all); do
  vm_wait_ssh "$vm" 900 || die "$vm is not reachable over SSH after 900 s. Teardown: $(t2_teardown_cmd)"
  log "$vm: node preparation and Kubernetes $K8S_FROM binaries"
  vm_copy "$VM_DIR_POSIX/node-prep.sh" "$vm" "$VM_HOME/node-prep.sh"
  vm_prep "$vm" base
  vm_prep "$vm" binaries "$K8S_FROM" kubeadm kubelet kubectl
done
log "VMs ready: $(vm_all). Next: bash testbed/vm/cluster-init.sh${T2_SCENARIO_DIR:+ --scenario ${T2_SCENARIO_DIR#"$KP_ROOT"/}}"
log "Teardown: $(t2_teardown_cmd)"
