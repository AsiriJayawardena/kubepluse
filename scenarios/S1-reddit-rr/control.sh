#!/usr/bin/env bash
# S1 control: the same shape as inject.sh (label PATCHes on the same control-plane nodes)
# with a label no selector uses: add kubepulse.example.io/noop=1, hold, then remove it.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc label nodes -l "$CP_SELECTOR" "$CONTROL_LABEL=1" --overwrite
sleep "$CONTROL_HOLD_S"
kc label nodes -l "$CP_SELECTOR" "$CONTROL_LABEL-"
