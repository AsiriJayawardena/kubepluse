#!/usr/bin/env bash
# c18, the change: a new release of the price board. It raises the version of the image and adds an option for the
# colour of the page, which is misspelt. One kubectl apply, no waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c18/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c18-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc apply -f "$(kp_native_path "$CASE_DIR/release/price-board.yaml")"
