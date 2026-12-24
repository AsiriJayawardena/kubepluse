#!/usr/bin/env bash
# S10 setup (docs/specs/scenarios.md S10): a kubeadm v1.34.13 cluster on VMs (testbed/vm/create.sh and
# cluster-init.sh; kubepulse-t2-s10-cp, -w1, -w2; Calico v3.31.7), then the standard workloads: the S1
# probe DaemonSet on every node and manifests/workload.yaml (s10-web: Deployment, Service, PDB).
# Idempotent. Teardown: testbed/vm/down.sh (the runner does it).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S10-clean-upgrade/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S10-setup
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

bash "$KP_ROOT/testbed/vm/create.sh" --scenario "$SCENARIO_DIR"
bash "$KP_ROOT/testbed/vm/cluster-init.sh" --scenario "$SCENARIO_DIR"

log "standard workloads: probe DaemonSet and s10-web"
t2_kc apply -f "$(kp_native_path "$S1_DIR/manifests/probe.yaml")"
t2_kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/workload.yaml")"
t2_kc -n "$PROBE_NAMESPACE" rollout status ds/probe --timeout=300s
t2_kc -n "$S10_NAMESPACE" rollout status "deploy/$S10_DEPLOYMENT" --timeout=300s
