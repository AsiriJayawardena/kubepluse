#!/usr/bin/env bash
# S7 control (docs/specs/scenarios.md, S7: "the same pod under its limit"): the same ConfigMap patch
# with a target that still fits ($S7_CONTROL_MIB MiB under 64Mi). No waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

log "target_mib $S7_HEALTHY_MIB -> $S7_CONTROL_MIB (limit 64Mi)"
kc -n "$S7_NAMESPACE" patch configmap "$S7_CONFIGMAP" --type merge -p "{\"data\":{\"target_mib\":\"$S7_CONTROL_MIB\"}}"
