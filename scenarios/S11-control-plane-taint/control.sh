#!/usr/bin/env bash
# S11 control: add the matching toleration first, then do the same two steps as inject.sh
# (taint the control-plane nodes, restart the DaemonSet).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S11-control-plane-taint/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S11-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc -n "$S11_NAMESPACE" patch ds s11-agent --type=json \
  -p "[{\"op\":\"add\",\"path\":\"/spec/template/spec/tolerations/-\",\"value\":{\"key\":\"$NEW_TAINT_KEY\",\"operator\":\"Exists\",\"effect\":\"NoSchedule\"}}]"
kc -n "$S11_NAMESPACE" rollout status ds/s11-agent --timeout=120s
kc taint nodes -l "$CP_SELECTOR" "$NEW_TAINT_KEY:NoSchedule"
kc -n "$S11_NAMESPACE" rollout restart ds/s11-agent
