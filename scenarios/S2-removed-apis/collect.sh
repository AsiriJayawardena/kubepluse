#!/usr/bin/env bash
# S2 evidence into the directory given as $1 (the runner calls it before the action, into
# artifacts/pre, and after it, into artifacts/post). Best effort.
#   served-apis-<profile>.txt   `kubectl api-versions` of the source and the target cluster
#   dry-run-<serving>.tsv       the verify.sh dry-run result per manifest file
#   objects.yaml                the S2 objects as stored in the source cluster (served at current versions)
#   last-applied.txt            the apiVersion in each object's last-applied annotation
#   pre only: findings-from-manifests.json and from-manifests-match.json, `kubepulse analyze
#             --from-manifests` on the same manifests the cluster got (the runner's analysis used the snapshot)
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S2-removed-apis/lib-s2.sh
. "$SCENARIO_DIR/lib-s2.sh"
KP_LOG_TAG=S2-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }

kc api-versions >"$OUT/served-apis-$PROFILE.txt" 2>>"$OUT/errors.txt" || note "api-versions failed on $PROFILE"
kc version -o json >"$OUT/server-version-$PROFILE.json" 2>>"$OUT/errors.txt" || note "version failed on $PROFILE"
kc get cronjobs.batch,poddisruptionbudgets.policy -n "$S2_NAMESPACE" -o yaml >"$OUT/objects.yaml" 2>>"$OUT/errors.txt" || note "get objects failed"
kc get podsecuritypolicies.policy -o yaml >>"$OUT/objects.yaml" 2>>"$OUT/errors.txt" || true
kc get cronjobs.batch,poddisruptionbudgets.policy -n "$S2_NAMESPACE" -o jsonpath='{range .items[*]}{.kind}{"/"}{.metadata.name}{"\t"}{.metadata.annotations.kubectl\.kubernetes\.io/last-applied-configuration}{"\n"}{end}' 2>>"$OUT/errors.txt" |
  awk -F'\t' '{ match($2, /"apiVersion":"[^"]*"/); print $1, substr($2, RSTART, RLENGTH) }' >"$OUT/last-applied.txt" || note "last-applied failed"
(
  load_profile "$TARGET_PROFILE"
  require_sandbox_context "$KCTX"
  kc api-versions >"$OUT/served-apis-$TARGET_PROFILE.txt" 2>>"$OUT/errors.txt" || note "api-versions failed on $TARGET_PROFILE"
  kc version -o json >"$OUT/server-version-$TARGET_PROFILE.json" 2>>"$OUT/errors.txt" || note "version failed on $TARGET_PROFILE"
  s2_dry_run_dir "$(s2_manifest_dir)" "$OUT/dry-run-target.tsv"
)
s2_dry_run_dir "$(s2_manifest_dir)" "$OUT/dry-run-source.tsv"

# The same manifests through `analyze --from-manifests` (pre-action collection only).
case "$OUT" in
  */pre)
    if [ -n "${KP_RUN_DIR:-}" ]; then
      if command -v kubepulse >/dev/null 2>&1; then
        kubepulse analyze --from-manifests "$(s2_manifest_dir)" --current "$CURRENT_VERSION" --target "$TARGET_VERSION" --format json >"$OUT/findings-from-manifests.json" 2>>"$OUT/errors.txt"
      elif command -v uv >/dev/null 2>&1; then
        (cd "$KP_ROOT/core" && uv run --quiet kubepulse analyze --from-manifests "$(kp_native_path "$(s2_manifest_dir)")" --current "$CURRENT_VERSION" --target "$TARGET_VERSION" --format json) >"$OUT/findings-from-manifests.json" 2>>"$OUT/errors.txt"
      fi
      rc=$?
      if { [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && [ -s "$OUT/findings-from-manifests.json" ]; then
        flag=""
        [ "${KP_MODE:-fault}" = control ] && flag="--control"
        # shellcheck disable=SC2086 # flag is empty or one option
        "$KP_PY" "$KP_ROOT/scenarios/lib/scenario_tool.py" match-findings "$OUT/findings-from-manifests.json" "$SCENARIO_DIR/scenario.yaml" $flag >"$OUT/from-manifests-match.json" 2>>"$OUT/errors.txt" || note "match-findings failed"
      else
        note "analyze --from-manifests exited $rc"
      fi
    fi
    ;;
esac
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
