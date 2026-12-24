#!/usr/bin/env bash
# S13 fault precondition: boot the worker with systemd.unified_cgroup_hierarchy=0 (cgroup v1) through
# a GRUB drop-in, update-grub and a reboot (lib-s13.sh). Unlike Tier 1 inject scripts it waits for the
# reboot, because the next step reads node facts over SSH. kubelet 1.34 still starts on cgroup v1.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S13-cgroup-v1/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S13-cgroup-v1/lib-s13.sh
. "$SCENARIO_DIR/lib-s13.sh"
KP_LOG_TAG=S13-inject
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

s13_set_cgroup_hierarchy "$S13_NODE" "$S13_FAULT_VALUE"
