#!/usr/bin/env bash
# S10 evidence into DIR ($1): nodes (wide), pods of the workloads with their nodes, the PDB, the
# Calico status, and the flag NAMES in every node's kubeadm-flags.env (values dropped), which show
# whether kubeadm 1.35 removed --pod-infra-container-image during the upgrade (scenario.yaml notes).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S10-clean-upgrade/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S10-collect
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

OUT="${1:?usage: collect.sh DIR}"
mkdir -p "$OUT"
t2_kc get nodes -o wide >"$OUT/nodes-wide.txt" 2>&1 || true
t2_kc get pods -n "$S10_NAMESPACE" -o wide >"$OUT/pods-s10.txt" 2>&1 || true
t2_kc get pods -n "$PROBE_NAMESPACE" -o wide >"$OUT/pods-probe.txt" 2>&1 || true
t2_kc get pdb -A >"$OUT/pdb.txt" 2>&1 || true
t2_kc get tigerastatus >"$OUT/tigerastatus.txt" 2>&1 || true
for vm in $(vm_all); do
  vm_sh "$vm" "grep -o -- '--[a-z0-9-]*' /var/lib/kubelet/kubeadm-flags.env || true" >"$OUT/kubeadm-flags-names-$vm.txt" 2>&1 || true
done
log "evidence in $OUT"
