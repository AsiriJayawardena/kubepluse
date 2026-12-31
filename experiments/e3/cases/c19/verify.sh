#!/usr/bin/env bash
# c19, one look at the app: exit 0 complete, 10 stuck for STALL_S or longer, 11 still young, 2 when it could not be
# read.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c19/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c19-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/stuck.sh
. "$KP_ROOT/experiments/e3/cases/lib/stuck.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c19-verify.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

case_stuck "$TMP" "DaemonSet/$APP_NAMESPACE/$APP" "app=$APP" "$STALL_S"
