#!/usr/bin/env bash
# S2, strict check: does an API server take the file KP_REM_FILE (server-side dry run, unknown fields
# refused)? In phase `after` the target version is asked, in the others the current one.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S2-check
case "$(rem_phase)" in
  after) asked="$TARGET_PROFILE" version="$TARGET_VERSION" ;;
  *) asked="$PROFILE" version="$CURRENT_VERSION" ;;
esac
load_profile "$asked"
require_sandbox_context "$KCTX"
[ -f "${KP_REM_FILE:-}" ] || rem_result error "" "KP_REM_FILE names no file"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s2-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

if kc apply --dry-run=server --validate=strict -f "$(kp_native_path "$KP_REM_FILE")" -o name >"$TMP/out" 2>"$TMP/err"; then
  rem_result pass "" "Kubernetes $version takes the file: $(tr -d '\r' <"$TMP/out" | head -n 1)" "asked=$version"
fi
if [ "$(rem_tool classify "$(kp_native_path "$TMP/err")" | tr -d '\r')" = unreachable ]; then
  rem_result error "" "Kubernetes $version did not answer: $(rem_first_line "$TMP/err")"
fi
rem_result fail refused_by_target "Kubernetes $version refuses the file: $(rem_first_line "$TMP/err")" "final:=true" "asked=$version"
