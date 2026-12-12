#!/usr/bin/env bash
# testbed/vm/down.sh: TEARDOWN for the Tier 2 VMs. Deletes and purges kubepulse-t2-<T2_NAME>-*
# VMs and the private kubeconfig. Run this first if anything goes wrong.
# Refuses any VM not named kubepulse-t2-*. It does not need the sandbox context check,
# because it only deletes VMs (never talks to the Kubernetes API), so teardown always works.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-down'
load_vm_env
require_cmd multipass

existing=""
for vm in $(vm_all); do
  require_vm_name "$vm"
  if vm_exists "$vm"; then existing="$existing $vm"; fi
done
if [ -n "$existing" ]; then
  log "deleting VMs:$existing"
  # shellcheck disable=SC2086 # one argument per VM name
  multipass delete --purge $existing
else
  log "no VMs named $T2_PREFIX-*"
fi
rm -rf "$T2_CACHE"
log "done"
