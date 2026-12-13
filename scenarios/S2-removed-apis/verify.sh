#!/usr/bin/env bash
# S2 verify (docs/specs/scenarios.md, S2): does the serving API server accept the manifests?
# `kubectl apply --dry-run=server` of every manifest file against the serving cluster: the 1.24
# source before the cutover, the 1.25 target after it. Impacted when the API server answers that it
# has no such kind/version (the "removed" error).
#
# value = accepted files / files. Prints one JSON line.
# Exit codes: 0 healthy (all accepted), 10 impacted (fewer than IMPACTED_BELOW accepted, all failures
# being removed-API errors), 11 degraded (some rejected), 2 probe error (a failure that is not a
# removed-API error, for example the API server is unreachable).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S2-removed-apis/lib-s2.sh
. "$SCENARIO_DIR/lib-s2.sh"
KP_LOG_TAG=S2-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=manifests_accepted_ratio
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kp-s2-verify.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT
mdir="$(s2_manifest_dir)"
serving="$(s2_serving)"

if [ "$serving" = target ]; then
  (
    load_profile "$TARGET_PROFILE"
    require_sandbox_context "$KCTX"
    s2_dry_run_dir "$mdir" "$TMP_DIR/result.tsv"
    printf '%s %s %s\n' "$S2_OK" "$S2_TOTAL" "$S2_ERRORS" >"$TMP_DIR/counts"
  )
else
  s2_dry_run_dir "$mdir" "$TMP_DIR/result.tsv"
  printf '%s %s %s\n' "$S2_OK" "$S2_TOTAL" "$S2_ERRORS" >"$TMP_DIR/counts"
fi
[ -s "$TMP_DIR/counts" ] || {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=no dry-run result"
  exit 2
}
read -r ok total errors <"$TMP_DIR/counts"
failed="$(awk -F'\t' '$2 != "ok" {printf "%s\"%s\"", (n++ ? "," : ""), $1}' "$TMP_DIR/result.tsv")"
first_msg="$(awk -F'\t' '$2 != "ok" {print $3; exit}' "$TMP_DIR/result.tsv" | tr -d '"\\')"

if [ "$errors" -gt 0 ]; then
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$first_msg" "serving=$serving"
  exit 2
fi
ratio="$(awk -v o="$ok" -v t="$total" 'BEGIN { if (t > 0) printf "%.4f", o / t; else printf "0" }')"
state="$(ratio_state "$ratio" "$HEALTHY_MIN" "$IMPACTED_BELOW")"
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$ratio" "state=$state" \
  "serving=$serving" "accepted:=$ok" "files:=$total" "failed:=[$failed]" "first_error=$first_msg"
case "$state" in
  healthy) exit 0 ;;
  impacted) exit 10 ;;
  *) exit 11 ;;
esac
