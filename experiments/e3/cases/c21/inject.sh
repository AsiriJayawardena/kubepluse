#!/usr/bin/env bash
# c21, the change: somebody wants to give the small helper container less memory, and does not name it. The command
# then changes every container of the app. One change, no waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c21/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c21-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc -n "$APP_NAMESPACE" set resources "deployment/$APP" --requests=memory=32Mi --limits=memory=48Mi
