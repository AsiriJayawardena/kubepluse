#!/usr/bin/env bash
# c14, setup: a cluster of the current version whose second worker has an old kubelet flag (the profile sets it),
# with an ordinary app on it.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c14/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c14-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/objects.sh
. "$KP_ROOT/experiments/e3/cases/lib/objects.sh"

case_objects "$CASE_DIR" "$APP_NAMESPACE"
log "ready on $KCTX"
