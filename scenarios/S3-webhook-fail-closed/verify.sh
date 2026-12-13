#!/usr/bin/env bash
# S3 verify (docs/specs/scenarios.md, S3): ask the API server to admit a pod in namespace s3-probe
# REJECT_ATTEMPTS times, as a server-side dry run (`kubectl create --dry-run=server`), which runs
# the validating webhooks (sideEffects None) without creating anything. Impacted when every
# attempt is rejected with a webhook error ("failed calling webhook").
#
# value = admitted attempts / attempts. Prints one JSON line.
# Exit codes: 0 healthy (all admitted), 10 impacted (all rejected by the webhook), 11 degraded
# (mixed), 2 probe error (a failure that is not a webhook rejection, for example the API server
# is unreachable).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=pod_admission_success_ratio
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kp-s3-verify.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

POD_YAML="apiVersion: v1
kind: Pod
metadata:
  name: s3-probe
  namespace: $S3_PROBE_NS
spec:
  automountServiceAccountToken: false
  containers:
    - name: probe
      image: $PROBE_IMAGE
      command: [\"sleep\", \"60\"]
"

admitted=0
rejected=0
other=0
last_error=""
i=0
while [ "$i" -lt "$REJECT_ATTEMPTS" ]; do
  i=$((i + 1))
  if printf '%s' "$POD_YAML" | kc create -f - --dry-run=server -o name >"$TMP_DIR/out" 2>"$TMP_DIR/err"; then
    admitted=$((admitted + 1))
  elif grep -q 'failed calling webhook' "$TMP_DIR/err"; then
    rejected=$((rejected + 1))
    last_error="$(tr -d '\r' <"$TMP_DIR/err" | head -n 1 | cut -c1-240)"
  else
    other=$((other + 1))
    last_error="$(tr -d '\r' <"$TMP_DIR/err" | head -n 1 | cut -c1-240)"
  fi
  [ "$i" -lt "$REJECT_ATTEMPTS" ] && sleep 1
done

if [ "$other" -gt 0 ]; then
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$last_error"
  exit 2
fi
ratio="$(awk -v a="$admitted" -v n="$REJECT_ATTEMPTS" 'BEGIN { printf "%.4f", a / n }')"
if [ "$admitted" -eq "$REJECT_ATTEMPTS" ]; then
  state=healthy
  rc=0
elif [ "$rejected" -eq "$REJECT_ATTEMPTS" ]; then
  state=impacted
  rc=10
else
  state=degraded
  rc=11
fi
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$ratio" "state=$state" \
  "attempts:=$REJECT_ATTEMPTS" "admitted:=$admitted" "rejected_by_webhook:=$rejected" "last_error=$last_error"
exit "$rc"
