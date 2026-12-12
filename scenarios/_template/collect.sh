#!/usr/bin/env bash
# Template collect (optional): scenario-specific evidence into the directory given as $1.
# The runner calls it before the action (artifacts/pre) and after it (artifacts/post).
# Best effort: never fail the run because one item could not be collected.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/_template/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG="$SCENARIO_ID-collect"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
mkdir -p "$1"
kc get nodes -o wide >"$1/nodes.txt" 2>&1 || true
