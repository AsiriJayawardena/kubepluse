#!/usr/bin/env bash
# S14, strict check: the rollout is complete, and every copy serves the app's page. verify.sh is content with
# one ready copy.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S14-bad-image/remediate/remediate.env
. "$SCENARIO_DIR/remediate/remediate.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S14-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s14-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "Deployment/$S14_NAMESPACE/$S14_DEPLOYMENT" >"$TMP/line"
rc=$?
if [ "$rc" -ne 0 ]; then
  cat "$TMP/line"
  exit "$rc"
fi
for pod in $(kp_py "$KP_JSON_PY" get "$(kp_native_path "$TMP/line")" pods | tr -d '[]",\r'); do
  if ! rem_pod_page "$S14_NAMESPACE" "$pod" 8080 / >"$TMP/page" 2>"$TMP/err"; then
    [ "$(rem_tool classify "$(kp_native_path "$TMP/err")" | tr -d '\r')" != unreachable ] || rem_result error "" "$pod could not be asked: $(rem_first_line "$TMP/err")"
    rem_result fail wrong_page "$pod does not serve its page: $(rem_first_line "$TMP/err")"
  fi
  grep -qF -- "$S14_PAGE_TEXT" "$TMP/page" || rem_result fail wrong_page "$pod serves another page: $(head -n 1 "$TMP/page" | cut -c1-80)"
done
cat "$TMP/line"
