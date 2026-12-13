#!/usr/bin/env bash
# S3 fault (docs/specs/scenarios.md, S3): scale the webhook backend to 0. The API server can no
# longer reach the fail-closed webhook, so it rejects every pod CREATE (kube-system included).
# Exactly one state change, no waiting. The spec's alternative, draining the backend's node, is
# the E3 re-injection variant (Phase 3).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc -n "$S3_WEBHOOK_NS" scale deploy/s3-webhook --replicas=0
