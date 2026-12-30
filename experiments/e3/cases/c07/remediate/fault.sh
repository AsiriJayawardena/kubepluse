#!/usr/bin/env bash
# c07, the change: a cluster of the target version gets the apps as they are now, and in the evening the job of
# the operations team starts the renderer.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c07/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c07-fault
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/target.sh
. "$KP_ROOT/experiments/e3/cases/lib/target.sh"

case_target_up >&2 || rem_result error "" "the cluster of $TARGET_VERSION could not be made"
case_target_copy "$APP_NAMESPACE" deployments.apps,services,configmaps >&2 || rem_result error "" "the apps could not be created on $TARGET_VERSION"
case_on_target kc -n "$APP_NAMESPACE" scale "deployment/$APP" --replicas="$EVENING_COPIES" >&2 || rem_result error "" "$APP could not be started"
rem_result pass "" "$APP starts on $TARGET_VERSION"
