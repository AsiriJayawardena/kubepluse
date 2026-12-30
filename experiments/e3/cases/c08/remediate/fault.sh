#!/usr/bin/env bash
# c08, the change: a cluster of the target version gets the apps as they are now, and an operator marks its node
# for an inspection.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c08/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c08-fault
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/target.sh
. "$KP_ROOT/experiments/e3/cases/lib/target.sh"
# shellcheck source=experiments/e3/cases/c08/profile.sh
. "$CASE_DIR/profile.sh"

case_target_up >&2 || rem_result error "" "the cluster of $TARGET_VERSION could not be made"
case_on_target install_profile >&2 || rem_result error "" "the profile could not be put on the node"
case_target_copy "$APP_NAMESPACE" daemonsets.apps,deployments.apps,services >&2 || rem_result error "" "the apps could not be created on $TARGET_VERSION"
case_on_target kc label nodes --all inspection=on >&2 || rem_result error "" "the node could not be marked"
rem_result pass "" "$APP starts on $TARGET_VERSION"
