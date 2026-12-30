#!/usr/bin/env bash
# c22, the change: two releases of the feed import, shortly after each other. The first asks for 100 processors
# where 100 thousandths were meant. The second only adds a note, and it is the newest change when somebody looks.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c22/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c22-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

kc apply -f "$(kp_native_path "$CASE_DIR/release/1-more-cpu.yaml")"
sleep "$CHANGE_GAP_S"
kc apply -f "$(kp_native_path "$CASE_DIR/release/2-on-call.yaml")"
