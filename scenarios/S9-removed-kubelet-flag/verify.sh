#!/usr/bin/env bash
# S9 verify (docs/specs/scenarios.md S9): is the worker kubepulse-t2-s9-w1 Ready? Vantage point: the
# API server (Ready) plus SSH (the kubelet's systemd state, evidence only), which both work while the
# worker's kubelet is down. Prints one JSON line (metric node_ready).
# Exit codes: 0 healthy (Ready True), 10 impacted (Ready False or Unknown), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S9-removed-kubelet-flag/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S9-verify
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

t2_verify_node_ready "$S9_NODE" "kb_id=$S9_KB_ID"
exit $?
