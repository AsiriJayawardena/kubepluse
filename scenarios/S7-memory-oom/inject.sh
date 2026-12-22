#!/usr/bin/env bash
# S7 fault (docs/specs/scenarios.md, S7, mechanism a): raise the workload's memory target to
# $S7_FAULT_MIB MiB, above its 64Mi limit, so the container is OOMKilled and crash-loops. One state
# change (the ConfigMap the container re-reads), no waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"

log "target_mib $S7_HEALTHY_MIB -> $S7_FAULT_MIB (limit 64Mi)"
kp_mark_fault S7
kc -n "$S7_NAMESPACE" patch configmap "$S7_CONFIGMAP" --type merge -p "{\"data\":{\"target_mib\":\"$S7_FAULT_MIB\"}}"
