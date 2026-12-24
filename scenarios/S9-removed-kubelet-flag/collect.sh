#!/usr/bin/env bash
# S9 evidence into DIR ($1): nodes (wide), the worker's kubelet systemd state, its last 200 journal
# lines and the first line matching S9_FAILURE_PATTERN (kubelet-failure.json), the installed kubelet
# version, and the flag NAMES in its kubeadm-flags.env (values dropped), which show whether
# `kubeadm upgrade node` kept the flag.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S9-removed-kubelet-flag/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S9-collect
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

OUT="${1:?usage: collect.sh DIR}"
mkdir -p "$OUT"
t2_kc get nodes -o wide >"$OUT/nodes-wide.txt" 2>&1 || true
t2_kubelet_failure_evidence "$S9_NODE" "$OUT" "$S9_FAILURE_PATTERN"
vm_sh "$S9_NODE" "grep -o -- '--[a-z0-9-]*' /var/lib/kubelet/kubeadm-flags.env || true" >"$OUT/kubeadm-flags-names.txt" 2>&1 || true
log "evidence in $OUT"
