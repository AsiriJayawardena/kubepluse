#!/usr/bin/env bash
# c07, strict check. Before the change: a pod made from the app's template gets the wanted seccomp profile on the
# current version (a dry run on the server; the app has no pods at that time). After it: the app is complete on
# the target version, and every container really runs with that profile.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c07/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c07-check
case "$(rem_phase)" in after) load_profile "$TARGET_PROFILE" ;; *) load_profile "$PROFILE" ;; esac
require_sandbox_context "$KCTX"
TOOL="$KP_ROOT/experiments/e3/cases/lib/seccomp_tool.py"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c07-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

if [ "$(rem_phase)" != after ]; then
  kc -n "$APP_NAMESPACE" get deployment "$APP" -o json >"$TMP/app" 2>"$TMP/err" || rem_result error "" "$APP could not be read: $(rem_first_line "$TMP/err")"
  kp_py "$TOOL" template <"$TMP/app" >"$TMP/template" || rem_result error "" "the template of $APP could not be read"
  if ! kc create -f - --dry-run=server -o json <"$TMP/template" >"$TMP/pod" 2>"$TMP/err"; then
    [ "$(rem_tool classify "$(kp_native_path "$TMP/err")" | tr -d '\r')" != unreachable ] || rem_result error "" "the API server did not answer: $(rem_first_line "$TMP/err")"
    rem_result fail rollout_incomplete "$CURRENT_VERSION refuses a pod made from the template: $(rem_first_line "$TMP/err")"
  fi
  # shellcheck disable=SC2086 # type and file are two arguments
  found="$(kp_py "$TOOL" check $WANTED_PROFILE <"$TMP/pod" | tr -d '\r')" || rem_result fail bad_pod_admitted "on $CURRENT_VERSION $found"
  rem_result pass "" "on $CURRENT_VERSION a pod of $APP gets the profile $WANTED_PROFILE"
fi

rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP" >"$TMP/line"
rc=$?
if [ "$rc" -ne 0 ]; then
  cat "$TMP/line"
  exit "$rc"
fi
kc -n "$APP_NAMESPACE" get pods -l "app=$APP" -o json >"$TMP/pods" 2>"$TMP/err" || rem_result error "" "the pods could not be read: $(rem_first_line "$TMP/err")"
# shellcheck disable=SC2086 # type and file are two arguments
found="$(kp_py "$TOOL" check $WANTED_PROFILE <"$TMP/pods" | tr -d '\r')" || rem_result fail bad_pod_admitted "on $TARGET_VERSION $found"
for pod in $(rem_pods "$TMP/line"); do
  # 2 means that a filter is in force (proc(5), "Seccomp").
  mode="$(kc -n "$APP_NAMESPACE" exec "$pod" -- grep Seccomp: /proc/1/status 2>"$TMP/err" | tr -d '\r')" || rem_result error "" "$pod could not be asked: $(rem_first_line "$TMP/err")"
  case "$mode" in *2) ;; *) rem_result fail bad_pod_admitted "on $TARGET_VERSION $pod runs without a filter ($mode)" ;; esac
done
cat "$TMP/line"
