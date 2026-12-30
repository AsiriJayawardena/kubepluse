#!/usr/bin/env bash
# c02, the change that `kubeadm upgrade apply` 1.24 makes: the label node-role.kubernetes.io/master goes away on
# the control-plane nodes. One state change, no waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c02/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c02-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"

kc label nodes -l "$CP_LABEL" "$OLD_LABEL-"
