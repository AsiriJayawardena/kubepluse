#!/usr/bin/env bash
# testbed/vm/down.sh [--scenario DIR]: TEARDOWN for the Tier 2 VMs. Run this first if anything
# goes wrong. It never talks to the Kubernetes API, so it needs no sandbox context and always works.
#   multipass: deletes and purges kubepulse-t2-<T2_NAME>-* VMs (refuses any other name).
#   azure:     deletes the resource group kubepulse-t2-<T2_NAME> and everything in it (refuses any
#              other name), waits for the deletion and confirms that the group is gone.
# Then removes the private kubeconfig, SSH key and SSH config in .cache/vm/<prefix>/.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-down'
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)
      [ $# -ge 2 ] || die "--scenario needs a directory"
      t2_use_scenario "$2"
      shift
      ;;
    *) die "usage: down.sh [--scenario DIR]" ;;
  esac
  shift
done
load_vm_env
case "$T2_PROVIDER" in
  azure) require_cmd az "Azure CLI" ;;
  *) t2_require_provider_tools ;;
esac
log "teardown of $T2_PREFIX ($T2_PROVIDER)"
t2_provider_down
case "$T2_CACHE" in
  */.cache/vm/kubepulse-t2-*) rm -rf "$T2_CACHE" ;;
  *) die "refusing to remove unexpected cache path $T2_CACHE" ;;
esac
log "done"
