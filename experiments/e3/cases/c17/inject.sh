#!/usr/bin/env bash
# c17, the change: the team applies its file again with a new tag for the metrics exporter, and the registry
# has no such tag. One kubectl apply, no waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c17/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c17-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

file="$CASE_DIR/manifests/storefront.yaml"
[ "$(grep -cF "image: $IMAGE_BEFORE" "$file")" = 1 ] || die "$file does not name $IMAGE_BEFORE exactly once"
log "$APP_NAMESPACE/$APP: $IMAGE_BEFORE -> $IMAGE_AFTER"
sed "s|image: $IMAGE_BEFORE|image: $IMAGE_AFTER|" "$file" | kc apply -f -
