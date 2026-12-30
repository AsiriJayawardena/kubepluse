#!/usr/bin/env bash
# c16, setup: a cluster of the current version with the search app. Its autoscaler is created the way a program
# outside the cluster does it: with a client name of its own, at the old API version, and without `kubectl apply`.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c16/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c16-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/objects.sh
. "$KP_ROOT/experiments/e3/cases/lib/objects.sh"

case_objects "$CASE_DIR" "$APP_NAMESPACE"
kc create --field-manager=scaling-portal -f "$(kp_native_path "$CASE_DIR/portal/autoscaler.yaml")"
log "ready on $KCTX"
