#!/usr/bin/env bash
# S8 cleanup: stop the runtime watcher and delete namespace s8. The cluster itself is deleted only
# when this run created it; a reused cluster such as kubepulse-default is kept. Idempotent.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"

kpruntime_watch_stop || true
if kp_cluster_created_by_run; then
  log "this run created $CLUSTER_NAME: deleting it"
  bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
  exit $?
fi
kc delete namespace "$S8_NAMESPACE" --ignore-not-found --wait=true --timeout=180s || exit 1
log "S8 removed from $KCTX (cluster kept: not created by this run)"
