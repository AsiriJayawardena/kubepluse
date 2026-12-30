#!/usr/bin/env bash
# c01, what must not get smaller: the BGP sessions that are up.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c01/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c01-coverage
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/calico.sh
. "$KP_ROOT/experiments/e3/cases/lib/calico.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c01-coverage.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

case_bgp_sessions "$TMP"
