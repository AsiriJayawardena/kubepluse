#!/usr/bin/env bash
# S8, strict check: the rollout is complete, and every copy serves the page of the version it claims to be
# (its label app.kubernetes.io/version). A copy without a working probe counts as ready without serving.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S8-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s8-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "Deployment/$S8_NAMESPACE/$S8_DEPLOYMENT" >"$TMP/line"
rc=$?
if [ "$rc" -ne 0 ]; then
  cat "$TMP/line"
  exit "$rc"
fi
for pod in $(kp_py "$KP_JSON_PY" get "$(kp_native_path "$TMP/line")" pods | tr -d '[]",\r'); do
  version="$(kc -n "$S8_NAMESPACE" get pod "$pod" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/version}' 2>"$TMP/err" | tr -d '\r')" ||
    rem_result error "" "the label of $pod could not be read: $(rem_first_line "$TMP/err")"
  if ! rem_pod_page "$S8_NAMESPACE" "$pod" "$S8_PORT" /index.html >"$TMP/page" 2>"$TMP/err"; then
    [ "$(rem_tool classify "$(kp_native_path "$TMP/err")" | tr -d '\r')" != unreachable ] || rem_result error "" "$pod could not be asked: $(rem_first_line "$TMP/err")"
    rem_result fail wrong_page "$pod does not serve its page: $(rem_first_line "$TMP/err")"
  fi
  page="$(tr -d '\r' <"$TMP/page" | head -n 1 | cut -c1-80)"
  [ -n "$version" ] && [ "$page" = "$version" ] || rem_result fail wrong_page "$pod says it is '$version' and serves '$page'"
done
cat "$TMP/line"
