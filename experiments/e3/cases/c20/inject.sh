#!/usr/bin/env bash
# c20, the change: a new release of the metrics gateway. It gives the program more memory, and it asks for the
# state of the app at a path that the app does not have. One kubectl apply, no waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c20/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c20-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc apply -f "$(kp_native_path "$CASE_DIR/release/batch-metrics.yaml")"
