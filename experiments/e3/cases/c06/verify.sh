#!/usr/bin/env bash
# c06, one look at the runtime class on the current version: exit 0 it is there, 10 it is not, 2 when it could not
# be read.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c06/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c06-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

found="$(kc get runtimeclasses.node.k8s.io "$APP" --ignore-not-found -o name 2>/dev/null)" || {
  kp_py "$KP_JSON_PY" object --ts "metric=runtime_class" "value:=null" "state=error" "error=kubectl get failed"
  exit 2
}
if [ -n "$found" ]; then
  kp_py "$KP_JSON_PY" object --ts "metric=runtime_class" "value:=1" "state=healthy"
  exit 0
fi
kp_py "$KP_JSON_PY" object --ts "metric=runtime_class" "value:=0" "state=impacted"
exit 10
