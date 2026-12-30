#!/usr/bin/env bash
# c08, setup: a cluster of the current version with the case's apps.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c08/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c08-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/c08/profile.sh
. "$CASE_DIR/profile.sh"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
install_profile || die "the seccomp profile could not be put on the nodes"
case_setup "$CASE_DIR" "$APP_NAMESPACE"
