#!/usr/bin/env bash
# S10 control precondition: a documented no-op. S10 has no fault; the clean upgrade, which
# scenarios/run-t2.sh runs in both modes, is the only action (scenario.yaml fault.method none).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S10-clean-upgrade/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S10-control
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

log "no-op: S10 has no fault (the clean upgrade is the action)"
