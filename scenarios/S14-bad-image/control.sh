#!/usr/bin/env bash
# S14 control (docs/specs/scenarios.md, S14): the same `kubectl set image` on the same Deployment,
# with the healthy image, plus a pod-template annotation change so a rollout actually happens.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
log "$S14_NAMESPACE/$S14_DEPLOYMENT container $S14_CONTAINER -> $S14_IMAGE_REPO:$S14_GOOD_TAG, template annotation kubepulse.example.io/s14-control=$stamp"
kc -n "$S14_NAMESPACE" set image "deployment/$S14_DEPLOYMENT" "$S14_CONTAINER=$S14_IMAGE_REPO:$S14_GOOD_TAG"
kc -n "$S14_NAMESPACE" patch "deployment/$S14_DEPLOYMENT" --type=merge \
  -p "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"kubepulse.example.io/s14-control\":\"$stamp\"}}}}}"
