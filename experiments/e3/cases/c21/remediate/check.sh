#!/usr/bin/env bash
# c21, strict check: no container was killed for its memory, the release is complete, and every copy answers from
# its index.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c21/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c21-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c21-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP" --require no-oom >"$TMP/line"
rc=$?
if [ "$rc" -ne 0 ]; then
  cat "$TMP/line"
  exit "$rc"
fi
pods="$(rem_pods "$TMP/line")"
[ -n "$pods" ] || rem_result error "" "the names of the pods could not be read"
for pod in $pods; do
  rem_page "$APP_NAMESPACE" "$pod" 8080 / "$TMP/page"
  grep -qF -- "$PAGE_TEXT" "$TMP/page" || rem_result fail wrong_page "$pod answers something else: $(head -n 1 "$TMP/page" | cut -c1-80)"
done
cat "$TMP/line"
