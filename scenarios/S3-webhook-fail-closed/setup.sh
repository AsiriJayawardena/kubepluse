#!/usr/bin/env bash
# S3 setup (docs/specs/scenarios.md, S3): testbed, a self-signed CA and serving certificate
# (openssl, in a temporary directory that is removed on exit), the single-replica HTTPS backend,
# then the fail-closed ValidatingWebhookConfiguration on pods CREATE in all namespaces.
# Order matters: the backend exists before the webhook, so the webhook never has to admit its own pods.
# Idempotent: a rerun reuses the CA stored (public part only) in ConfigMap s3-webhook-ca.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
require_cmd openssl
MANIFESTS="$(kp_native_path "$SCENARIO_DIR/manifests")"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"

# ------------------------------------------------------------------ 1. namespaces and CA
kc create namespace "$S3_WEBHOOK_NS" --dry-run=client -o yaml | kc apply -f - >/dev/null
kc create namespace "$S3_PROBE_NS" --dry-run=client -o yaml | kc apply -f - >/dev/null

ca_b64="$(kc -n "$S3_WEBHOOK_NS" get configmap s3-webhook-ca -o jsonpath='{.data.ca\.crt}' 2>/dev/null | tr -d '\r' | base64 | tr -d '\n')" || ca_b64=""
if [ -z "$ca_b64" ]; then
  # Keys live only in this temporary directory; the trap removes it. The serving key goes into
  # the cluster as Secret s3-webhook-tls (created, never read back) and nowhere else.
  TLS_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kp-s3-tls.XXXXXX")"
  trap 'rm -rf "$TLS_DIR"' EXIT
  log "1/4 generating a self-signed CA and a serving certificate for s3-webhook.$S3_WEBHOOK_NS.svc"
  (
    cd "$TLS_DIR"
    export MSYS_NO_PATHCONV=1
    openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout ca.key -out ca.crt -subj "/CN=kubepulse-s3-ca" 2>/dev/null
    openssl req -newkey rsa:2048 -nodes -keyout tls.key -out tls.csr -subj "/CN=s3-webhook.$S3_WEBHOOK_NS.svc" 2>/dev/null
    printf 'subjectAltName=DNS:s3-webhook.%s.svc,DNS:s3-webhook.%s.svc.cluster.local\nextendedKeyUsage=serverAuth\n' "$S3_WEBHOOK_NS" "$S3_WEBHOOK_NS" >ext.cnf
    openssl x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 2 -out tls.crt -extfile ext.cnf 2>/dev/null
  ) || die "openssl failed to generate the CA and serving certificate"
  kc -n "$S3_WEBHOOK_NS" create secret tls s3-webhook-tls \
    --cert="$(kp_native_path "$TLS_DIR/tls.crt")" --key="$(kp_native_path "$TLS_DIR/tls.key")" \
    --dry-run=client -o yaml | kc apply -f - >/dev/null
  kc -n "$S3_WEBHOOK_NS" create configmap s3-webhook-ca --from-file=ca.crt="$(kp_native_path "$TLS_DIR/ca.crt")" \
    --dry-run=client -o yaml | kc apply -f - >/dev/null
  ca_b64="$(base64 <"$TLS_DIR/ca.crt" | tr -d '\n')"
  rm -rf "$TLS_DIR"
else
  log "1/4 reusing the CA stored in ConfigMap s3-webhook-ca"
fi
[ -n "$ca_b64" ] || die "no CA bundle"

# ------------------------------------------------------------------ 2. backend
log "2/4 backend Deployment (1 replica) and Service"
kc apply -f "$MANIFESTS/webhook-backend.yaml"
kc -n "$S3_WEBHOOK_NS" rollout status deploy/s3-webhook --timeout="${SETUP_TIMEOUT_S}s"

# ------------------------------------------------------------------ 3. webhook
log "3/4 ValidatingWebhookConfiguration $S3_WEBHOOK_NAME (pods CREATE, all namespaces, failurePolicy Fail)"
sed "s|__CA_BUNDLE__|$ca_b64|" "$SCENARIO_DIR/manifests/webhook-config.yaml.tmpl" | kc apply -f -

# ------------------------------------------------------------------ 4. healthy
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
log "4/4 waiting up to ${SETUP_TIMEOUT_S}s for verify.sh to report healthy"
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
log "S3 precondition ready on $KCTX"
