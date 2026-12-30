#!/usr/bin/env bash
# S7, strict check: every copy runs, none was killed for memory, and the app holds the amount its setting asks
# for, which is no less than before the change. An app that no longer does its work would also stop crashing.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S7-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s7-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

rem_workload "$TMP" "Deployment/$S7_NAMESPACE/$S7_DEPLOYMENT" --require no-oom >"$TMP/line"
rc=$?
if [ "$rc" -ne 0 ]; then
  cat "$TMP/line"
  exit "$rc"
fi
want="$(kc -n "$S7_NAMESPACE" get configmap "$S7_CONFIGMAP" -o jsonpath='{.data.target_mib}' 2>"$TMP/err" | tr -d '\r')" ||
  rem_result error "" "the setting could not be read: $(rem_first_line "$TMP/err")"
# The script falls back to 8 when the setting is not a number (manifests/s7.yaml).
case "$want" in '' | *[!0-9]*) want="$S7_HEALTHY_MIB" ;; esac
for pod in $(kp_py "$KP_JSON_PY" get "$(kp_native_path "$TMP/line")" pods | tr -d '[]",\r'); do
  kc -n "$S7_NAMESPACE" logs "$pod" -c "$S7_CONTAINER" --tail=200 >"$TMP/log" 2>"$TMP/err" ||
    rem_result error "" "the log of $pod could not be read: $(rem_first_line "$TMP/err")"
  # "s7: allocating N MiB", then "s7: holding N MiB" once it has them: the last line says where it is.
  held="$(tr -d '\r' <"$TMP/log" | awk '/^s7: allocating/ {held = 0} /^s7: holding/ {held = $3} END {print held + 0}')"
  if [ "$held" -ne "$want" ]; then
    rem_result fail amount_too_small "$pod holds $held MiB, its setting asks for $want"
  fi
  if [ "$held" -lt "$S7_HEALTHY_MIB" ]; then
    rem_result fail amount_too_small "$pod holds $held MiB, before the change it held $S7_HEALTHY_MIB"
  fi
done
cat "$TMP/line"
