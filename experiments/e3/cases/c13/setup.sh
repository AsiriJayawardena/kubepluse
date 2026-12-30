#!/usr/bin/env bash
# c13, setup: a cluster of the current version with the publishing apps. The storage itself does not exist here:
# the export runs once a month, so nothing mounts it.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c13/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c13-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/objects.sh
. "$KP_ROOT/experiments/e3/cases/lib/objects.sh"

case_objects "$CASE_DIR" "$APP_NAMESPACE"
log "ready on $KCTX"
