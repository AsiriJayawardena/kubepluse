#!/usr/bin/env bash
# S11 fault (fault-equivalent of kubeadm 1.24 `upgrade apply`; equivalence argument and sources
# in scenario.yaml): add the control-plane taint to control-plane nodes, then restart the
# DaemonSet so its pods are recreated, as happens on the next rollout or node restart.
# No waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S11-control-plane-taint/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S11-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc taint nodes -l "$CP_SELECTOR" "$NEW_TAINT_KEY:NoSchedule"
kc -n "$S11_NAMESPACE" rollout restart ds/s11-agent
