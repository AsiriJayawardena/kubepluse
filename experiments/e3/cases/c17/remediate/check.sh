#!/usr/bin/env bash
# c17, strict check: the release is complete, every copy serves the shop's page, and the exporter beside it
# reports numbers from that copy's web server (nginx_up 1).
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c17/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c17-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c17-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP" >"$TMP/line"
rc=$?
if [ "$rc" -ne 0 ]; then
  cat "$TMP/line"
  exit "$rc"
fi
pods="$(rem_pods "$TMP/line")"
[ -n "$pods" ] || rem_result error "" "the names of the pods could not be read"
for pod in $pods; do
  case_page "$APP_NAMESPACE" "$pod" 8080 / "$TMP/page"
  grep -qF -- "$PAGE_TEXT" "$TMP/page" || rem_result fail wrong_page "$pod serves another page: $(head -n 1 "$TMP/page" | cut -c1-80)"
  case_page "$APP_NAMESPACE" "$pod" 9113 /metrics "$TMP/numbers"
  tr -d '\r' <"$TMP/numbers" | grep -Eq '^nginx_up(\{[^}]*\})? 1$' || rem_result fail wrong_page "the exporter of $pod does not reach its web server"
done
cat "$TMP/line"
