#!/usr/bin/env bash
# S13 setup (docs/specs/scenarios.md S13): a kubeadm v1.34.13 cluster on VMs (testbed/vm/create.sh and
# cluster-init.sh): kubepulse-t2-s13-cp and kubepulse-t2-s13-w1, Calico v3.31.7, both nodes on
# Ubuntu 22.04's default cgroup v2. Idempotent. Teardown: testbed/vm/down.sh (the runner does it).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S13-cgroup-v1/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S13-setup
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

bash "$KP_ROOT/testbed/vm/create.sh" --scenario "$SCENARIO_DIR"
bash "$KP_ROOT/testbed/vm/cluster-init.sh" --scenario "$SCENARIO_DIR"
