#!/usr/bin/env bash
# c23, strict check: every copy of the view gets the feed with the setting that it has, and the view is complete.
# The feed comes first, because it is the failure. A probe that no longer asks for it hides it.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c23/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c23-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c23-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# In the pod: the same request that the app makes, up to three times. Prints what it got.
# shellcheck disable=SC2016 # expanded by the shell of the pod
IN_POD='for try in 1 2 3; do
  if wget -q -T 3 -O - "http://stock-feed/$(cat /settings/feed-path)" 2>&1; then break; fi
done'

kc -n "$APP_NAMESPACE" get pods -l "app=$APP" -o json >"$TMP/pods" 2>"$TMP/err" || rem_result error "" "the pods could not be read: $(rem_first_line "$TMP/err")"
running="$(kp_py -c '
import json, sys
for pod in json.load(sys.stdin)["items"]:
    if pod["status"].get("phase") == "Running" and not pod["metadata"].get("deletionTimestamp"):
        print(pod["metadata"]["name"])
' <"$TMP/pods" | tr -d '\r')"
[ -n "$running" ] || rem_result fail rollout_incomplete "no copy of $APP runs"
for pod in $running; do
  kc -n "$APP_NAMESPACE" exec "$pod" -- sh -c "$IN_POD" >"$TMP/feed" 2>"$TMP/err" </dev/null ||
    rem_result error "" "$pod could not be asked: $(rem_first_line "$TMP/err")"
  grep -qF -- "$FEED_TEXT" "$TMP/feed" || rem_result fail wrong_page "$pod does not get its feed: $(head -n 1 "$TMP/feed" | cut -c1-120)"
done
rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP"
