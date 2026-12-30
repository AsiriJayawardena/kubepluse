#!/usr/bin/env bash
# c26, cleanup: delete the cluster and the registry beside it.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c26/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c26-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/c26/registry.sh
. "$CASE_DIR/registry.sh"

rc=0
bash "$KP_ROOT/testbed/down.sh" "$PROFILE" || rc=1
registry_down || rc=1
exit "$rc"
