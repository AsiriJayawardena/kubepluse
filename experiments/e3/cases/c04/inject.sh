#!/usr/bin/env bash
# c04, the change that `kubeadm upgrade apply` 1.24 makes: the control-plane nodes get a second taint,
# node-role.kubernetes.io/control-plane:NoSchedule. A taint of this kind does not move running pods, so the app
# is restarted, as the next rollout or the restart of the node would do. No waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c04/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c04-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"

kc taint nodes -l "$CP_LABEL" "$CP_LABEL:NoSchedule"
kc -n "$APP_NAMESPACE" rollout restart "deployment/$APP"
