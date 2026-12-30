#!/usr/bin/env bash
# c15, setup: a cluster of the current version with the accounting apps and a volume in AWS. The disk itself does
# not exist here: the closing of the books runs once a month, so nothing mounts it.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c15/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c15-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/objects.sh
. "$KP_ROOT/experiments/e3/cases/lib/objects.sh"

case_objects "$CASE_DIR" "$APP_NAMESPACE"
bound() { kc -n "$APP_NAMESPACE" get persistentvolumeclaim ledger-archive -o json 2>/dev/null | grep -q '"phase": "Bound"'; }
wait_until 60 3 bound || die "the claim was not bound to its volume"
log "ready on $KCTX"
