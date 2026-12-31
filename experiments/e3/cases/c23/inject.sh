#!/usr/bin/env bash
# c23, the change: somebody writes another path into the ConfigMap of the stock view. The feed does not have it. The
# pods read the setting anew each time, and the kubelet brings it to them within about a minute. No waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c23/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c23-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc apply -f "$(kp_native_path "$CASE_DIR/release/settings.yaml")"
