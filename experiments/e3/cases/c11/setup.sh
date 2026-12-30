#!/usr/bin/env bash
# c11, setup: a cluster of the current version, the backend of the cost labels with its certificate, then the
# webhook, then the app of the marketing team, whose pods already pass through it.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c11/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c11-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/lib/webhook.sh
. "$KP_ROOT/experiments/e3/cases/lib/webhook.sh"
MANIFESTS="$(kp_native_path "$CASE_DIR/manifests")"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
kc apply -f "$MANIFESTS/10-namespaces.yaml"
case_certificate "$APP_NAMESPACE" "$APP" "$APP-tls"
kc apply -f "$MANIFESTS/20-cost-tagger.yaml"
kc -n "$APP_NAMESPACE" rollout status "deployment/$APP" --timeout="${SETUP_TIMEOUT_S}s"
sed "s|caBundle: .*|caBundle: $CASE_CA|" "$CASE_DIR/manifests/30-webhook.yaml" | kc apply -f -
kc apply -f "$MANIFESTS/40-campaigns.yaml"
kc -n "$ASK_NAMESPACE" rollout status deployment/landing-pages --timeout="${SETUP_TIMEOUT_S}s"
wait_until "$SETUP_TIMEOUT_S" 5 case_check_passes "$CASE_DIR" || {
  KP_REM_PHASE=baseline bash "$CASE_DIR/remediate/check.sh" >&2 || true
  die "the webhook does not work after ${SETUP_TIMEOUT_S}s"
}
log "ready on $KCTX"
