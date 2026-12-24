#!/usr/bin/env bash
# S13 control precondition: the same GRUB drop-in, update-grub, reboot and wait as the fault, with
# systemd.unified_cgroup_hierarchy=1 (cgroup v2, Ubuntu 22.04's default). Then the same upgrade.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S13-cgroup-v1/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S13-cgroup-v1/lib-s13.sh
. "$SCENARIO_DIR/lib-s13.sh"
KP_LOG_TAG=S13-control
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

s13_set_cgroup_hierarchy "$S13_NODE" "$S13_CONTROL_VALUE"
