#!/usr/bin/env bash
# c03, setup: a cluster of the current version as kubeadm 1.23 sets it up, with the case's apps ready.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c03/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c03-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/lib/controlplane.sh
. "$KP_ROOT/experiments/e3/cases/lib/controlplane.sh"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
case_old_control_plane
kc taint nodes "$(rem_worker_nodes | tail -n 1)" workload=batch:NoSchedule
case_setup "$CASE_DIR" "$APP_NAMESPACE"
