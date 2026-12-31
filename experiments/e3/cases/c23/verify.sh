#!/usr/bin/env bash
# c23, one look at the app: exit 0 every copy is ready, 10 one is not, 2 when it could not be read.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c23/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c23-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c23-verify.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP"
