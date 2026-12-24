#!/usr/bin/env bash
# S9 setup (docs/specs/scenarios.md S9): a kubeadm v1.33.13 cluster on VMs (testbed/vm/create.sh and
# cluster-init.sh): kubepulse-t2-s9-cp and kubepulse-t2-s9-w1, Calico v3.31.7. Idempotent: existing
# VMs and an initialised control plane are reused. Teardown: testbed/vm/down.sh (the runner does it).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S9-removed-kubelet-flag/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S9-setup
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

bash "$KP_ROOT/testbed/vm/create.sh" --scenario "$SCENARIO_DIR"
bash "$KP_ROOT/testbed/vm/cluster-init.sh" --scenario "$SCENARIO_DIR"
