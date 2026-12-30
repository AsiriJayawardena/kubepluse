#!/usr/bin/env bash
# c24, strict check: the ledger runs, with every copy that is wanted.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c24/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c24-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c24-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "StatefulSet/$APP_NAMESPACE/$APP"
