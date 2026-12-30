#!/usr/bin/env bash
# c24, setup: a cluster whose last worker has the fast disk. The stock ledger runs there, with a volume on that disk.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c24/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c24-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/c24/node.sh
. "$CASE_DIR/node.sh"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
kc label nodes --all disk=standard --overwrite
kc label nodes "$(fast_node)" disk=fast --overwrite
case_setup "$CASE_DIR" "$APP_NAMESPACE"
