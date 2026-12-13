#!/usr/bin/env bash
# S3 cleanup: delete the scenario's kind cluster (every reported run starts on a fresh one). The CA and
# serving keys were only ever in a temporary directory that setup.sh removed, and in the cluster.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
