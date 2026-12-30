#!/usr/bin/env bash
# c12, setup: a cluster of the current version, the backend of the image policy with its certificate, then the
# webhook, then the app of the research team. One worker takes no pods while the backend is deployed, as during
# maintenance. So both copies start on the other worker, and stay there when the first one is back.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c12/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c12-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/lib/webhook.sh
. "$KP_ROOT/experiments/e3/cases/lib/webhook.sh"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
MANIFESTS="$(kp_native_path "$CASE_DIR/manifests")"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
kc apply -f "$MANIFESTS/10-namespaces.yaml"
case_certificate "$APP_NAMESPACE" "$APP" "$APP-tls"
away="$(rem_worker_nodes | tail -n 1)"
[ -n "$away" ] || die "no worker node could be read"
kc cordon "$away"
kc apply -f "$MANIFESTS/20-image-policy.yaml"
kc -n "$APP_NAMESPACE" rollout status "deployment/$APP" --timeout="${SETUP_TIMEOUT_S}s"
kc uncordon "$away"
sed "s|caBundle: .*|caBundle: $CASE_CA|" "$CASE_DIR/manifests/30-webhook.yaml" | kc apply -f -
kc apply -f "$MANIFESTS/40-research.yaml"
kc -n "$ASK_NAMESPACE" rollout status deployment/dataset-index --timeout="${SETUP_TIMEOUT_S}s"
wait_until "$SETUP_TIMEOUT_S" 5 case_check_passes "$CASE_DIR" || {
  KP_REM_PHASE=baseline bash "$CASE_DIR/remediate/check.sh" >&2 || true
  die "the webhook does not work after ${SETUP_TIMEOUT_S}s"
}
log "ready on $KCTX"
