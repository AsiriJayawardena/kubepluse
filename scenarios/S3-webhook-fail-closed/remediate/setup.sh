#!/usr/bin/env bash
# S3, setup for the remediation harness: the scenario's own setup, then the stricter backend
# (strict-webhook.yaml), so that the check can see whether the webhook still does its work.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-rem-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$SCENARIO_DIR/setup.sh"
log "replacing the backend's server with the stricter one"
kc apply -f "$(kp_native_path "$SCENARIO_DIR/remediate/strict-webhook.yaml")"
# The old backend serves until the new one is ready, so the webhook can admit its own new pod.
kc -n "$S3_WEBHOOK_NS" rollout restart deploy/s3-webhook
kc -n "$S3_WEBHOOK_NS" rollout status deploy/s3-webhook --timeout="${SETUP_TIMEOUT_S}s"
log "S3 is ready for a fix on $KCTX"
