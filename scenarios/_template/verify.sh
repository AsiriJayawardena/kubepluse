#!/usr/bin/env bash
# Template verify: one probe of the data path the fault breaks, from a vantage point the
# fault does not break (for example `kc exec` into a pod while the pod network is down).
# Prints ONE JSON line {"ts","metric","value","state",...}.
# Exit codes: 0 healthy, 10 impacted, 11 degraded, anything else a probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/_template/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG="$SCENARIO_ID-verify"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=TODO_metric
# value="$(...measure...)"
# state="$(ratio_state "$value" "$HEALTHY_MIN" "$IMPACTED_BELOW")"
# kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$value" "state=$state"
# case "$state" in healthy) exit 0 ;; impacted) exit 10 ;; *) exit 11 ;; esac

kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=template verify.sh"
exit 2
