#!/usr/bin/env bash
# S3, the change: every worker node is drained and comes back, one after another, as in an upgrade
# (rem_rolling_drain). inject.sh scales the backend to 0, which no fix could survive.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S3-webhook-fail-closed/remediate/remediate.env
. "$SCENARIO_DIR/remediate/remediate.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S3-fault
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s3-fault.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_rolling_drain "$(kp_native_path "$TMP")" "Deployment/$S3_WEBHOOK_NS/s3-webhook"
