#!/usr/bin/env bash
# S9 fault precondition: append the removed flag --register-schedulable=true to the worker's
# /var/lib/kubelet/kubeadm-flags.env and restart its kubelet (1.33 accepts it, deprecated). The real
# upgrade that then fails is run by scenarios/run-t2.sh (testbed/vm/upgrade.sh). No waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S9-removed-kubelet-flag/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S9-removed-kubelet-flag/lib-s9.sh
. "$SCENARIO_DIR/lib-s9.sh"
KP_LOG_TAG=S9-inject
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

s9_add_kubelet_flag "$S9_NODE" "$S9_FAULT_FLAG"
