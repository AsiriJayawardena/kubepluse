#!/usr/bin/env bash
# c06, setup: a cluster of the current version with the runtime class and the media apps, applied with
# `kubectl apply`, and an empty cluster of the target version.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c06/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c06-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/objects.sh
. "$KP_ROOT/experiments/e3/cases/lib/objects.sh"

case_objects "$CASE_DIR" "$APP_NAMESPACE"
log "ready on $KCTX"
# snapshots.sh looks at the current version only.
[ "${CASE_WITHOUT_TARGET:-}" != 1 ] || exit 0
(
  load_profile "$TARGET_PROFILE"
  require_sandbox_context "$KCTX"
  bash "$KP_ROOT/testbed/up.sh" "$TARGET_PROFILE"
  log "ready on $KCTX, the target version"
)
