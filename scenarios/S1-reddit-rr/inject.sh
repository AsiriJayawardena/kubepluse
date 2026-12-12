#!/usr/bin/env bash
# S1 fault (fault-equivalent of kubeadm 1.24 `upgrade apply`; equivalence argument and
# sources in scenario.yaml): remove the legacy master label from control-plane nodes.
# Exactly one state change, no waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc label nodes -l "$CP_SELECTOR" "$MASTER_LABEL-"
