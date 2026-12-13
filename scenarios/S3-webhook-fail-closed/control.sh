#!/usr/bin/env bash
# S3 control (docs/specs/scenarios.md, S3): scale the backend 1 -> 2. Required anti-affinity puts
# the second replica on the other worker, so the webhook has two ready backends on two nodes.
# Same object and the same API call (scale) as inject.sh.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc -n "$S3_WEBHOOK_NS" scale deploy/s3-webhook --replicas=2
kc -n "$S3_WEBHOOK_NS" rollout status deploy/s3-webhook --timeout=120s
