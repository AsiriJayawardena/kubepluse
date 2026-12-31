#!/usr/bin/env bash
# c19, the change: somebody gives a text in the ConfigMap another key. Running pods keep the text they started with.
# Then the DaemonSet is restarted, as on any night, and its new pods look for the old key.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c19/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c19-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc apply -f "$(kp_native_path "$CASE_DIR/release/texts.yaml")"
sleep "$CHANGE_GAP_S"
kc -n "$APP_NAMESPACE" rollout restart "daemonset/$APP"
