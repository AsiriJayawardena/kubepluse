#!/usr/bin/env bash
# c05, setup: a cluster of the current version with the checkout apps, applied with `kubectl apply`, and an empty
# cluster of the target version that has the same namespace.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c05/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c05-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
kc apply -f "$(kp_native_path "$CASE_DIR/manifests/checkout.yaml")"
kc -n "$APP_NAMESPACE" rollout status "deployment/$APP" --timeout="${SETUP_TIMEOUT_S}s"
log "ready on $KCTX"
# snapshots.sh looks at the current version only.
[ "${CASE_WITHOUT_TARGET:-}" != 1 ] || exit 0
(
  load_profile "$TARGET_PROFILE"
  require_sandbox_context "$KCTX"
  bash "$KP_ROOT/testbed/up.sh" "$TARGET_PROFILE"
  kc create namespace "$APP_NAMESPACE"
  log "ready on $KCTX, the target version"
)
