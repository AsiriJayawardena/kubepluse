#!/usr/bin/env bash
# S5 cleanup: stop the runtime watcher; on a reused cluster put the saved Corefile back when it
# differs (fault or control), restart CoreDNS and wait, then delete namespace s5 and the saved copy.
# Idempotent. A cluster this run created is deleted instead.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"

kpruntime_watch_stop || true
if kp_cluster_created_by_run; then
  log "this run created $CLUSTER_NAME: deleting it"
  bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
  exit $?
fi
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s5-cleanup.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
rc=0
if s5_restore kc "$TMP" 300; then
  rm -f "$(s5_saved_corefile)"
  log "the Corefile is the saved original"
else
  warn "the Corefile could not be restored; the original stays in $(s5_saved_corefile)"
  rc=1
fi
kc delete namespace "$S5_NAMESPACE" --ignore-not-found --wait=true --timeout=180s || rc=1
log "S5 removed from $KCTX (cluster kept: not created by this run)"
exit "$rc"
