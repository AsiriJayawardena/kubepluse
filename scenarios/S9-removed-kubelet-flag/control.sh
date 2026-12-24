#!/usr/bin/env bash
# S9 control precondition: the same edit of the same file and the same kubelet restart as the fault,
# with a flag that kubelet 1.34 still accepts (--v=2). Then the same real upgrade. No waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S9-removed-kubelet-flag/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S9-removed-kubelet-flag/lib-s9.sh
. "$SCENARIO_DIR/lib-s9.sh"
KP_LOG_TAG=S9-control
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

s9_add_kubelet_flag "$S9_NODE" "$S9_CONTROL_FLAG"
