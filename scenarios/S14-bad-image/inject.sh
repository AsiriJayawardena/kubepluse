#!/usr/bin/env bash
# S14 fault: point Deployment s14-web at a bad image. One state change, no waiting.
#   variant A: the tag the registry never had (s14-web:v2)          -> image_pull
#   variant B: the image that exits 1 at start (s14-web:v3)         -> crash_loop
# The change is made with `kubectl set image`, so the change journal records manager kubectl-set.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

case "$S14_VARIANT" in
  A) tag="$S14_MISSING_TAG" ;;
  B) tag="$S14_CRASH_TAG" ;;
  *) die "S14_VARIANT must be A or B, got '$S14_VARIANT'" ;;
esac
log "variant $S14_VARIANT: $S14_NAMESPACE/$S14_DEPLOYMENT container $S14_CONTAINER -> $S14_IMAGE_REPO:$tag"
kc -n "$S14_NAMESPACE" set image "deployment/$S14_DEPLOYMENT" "$S14_CONTAINER=$S14_IMAGE_REPO:$tag"
