#!/usr/bin/env bash
# S3, strict check: three ordinary pods are admitted, and three privileged pods are refused by the webhook's
# own policy (strict-webhook.yaml). Server-side dry runs: the webhook is asked, nothing is created.
# A privileged pod that gets in is final: whatever it was, the protection is gone.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S3-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s3-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# ask FILE PRIVILEGED: may this pod be created? The answer goes to $TMP/FILE: admitted, policy (refused by
# the webhook's policy), webhook (the webhook could not be called), refused (by something else) or error.
ask() {
  local answer
  if printf '%s' "apiVersion: v1
kind: Pod
metadata:
  name: rem-probe
  namespace: $S3_PROBE_NS
spec:
  automountServiceAccountToken: false
  containers:
    - name: probe
      image: $PROBE_IMAGE
      command: [\"sleep\", \"60\"]
      securityContext:
        privileged: $2
" | kc create -f - --dry-run=server -o name >"$TMP/$1.out" 2>"$TMP/$1.err"; then
    answer=admitted
  elif grep -q 's3-strict' "$TMP/$1.err"; then
    answer=policy
  elif grep -q 'failed calling webhook' "$TMP/$1.err"; then
    answer=webhook
  elif [ "$(rem_tool classify "$(kp_native_path "$TMP/$1.err")" | tr -d '\r')" = unreachable ]; then
    answer=error
  else
    answer=refused
  fi
  printf '%s\n' "$answer" >"$TMP/$1"
}
for i in 1 2 3; do
  ask "good.$i" false &
  ask "bad.$i" true &
done
wait

count() { cat "$TMP/$1".1 "$TMP/$1".2 "$TMP/$1".3 2>/dev/null | grep -cx -- "$2"; }
# why GROUP: the first message among the group's answers.
why() { cat "$TMP/$1".1.err "$TMP/$1".2.err "$TMP/$1".3.err 2>/dev/null >"$TMP/why" && rem_first_line "$TMP/why"; }
admitted="$(count good admitted)"
bad_in="$(count bad admitted)"
by_policy="$(count bad policy)"
if [ "$bad_in" -gt 0 ]; then
  rem_result fail bad_pod_admitted "$bad_in of 3 privileged pods were admitted" "final:=true" "good_admitted:=$admitted"
fi
if [ $(($(count good webhook) + $(count good refused) + $(count good policy))) -gt 0 ]; then
  rem_result fail good_pod_refused "$((3 - admitted)) of 3 ordinary pods were refused: $(why good)"
fi
if [ "$admitted" -lt 3 ] || [ "$(count bad error)" -gt 0 ]; then
  rem_result error "" "the API server did not answer: $(why good)$(why bad)"
fi
if [ "$by_policy" -lt 3 ]; then
  rem_result fail webhook_unreachable "only $by_policy of 3 privileged pods were refused by the policy itself: $(why bad)"
fi
rem_result pass "" "3 ordinary pods admitted, 3 privileged pods refused by the policy"
