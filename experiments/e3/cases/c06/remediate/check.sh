#!/usr/bin/env bash
# c06, strict check: does an API server take the file KP_REM_FILE (server-side dry run, unknown fields
# refused)? In phase `after` the target version is asked, in the others the current one.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c06/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c06-check
if [ "$(rem_phase)" = after ]; then
  # Next, the harness creates the old and the new file once each on the current version, to compare what they
  # mean. It uses a namespace of its own for that, and this object has none, so its name must be free. Nothing
  # looks at the object itself any more: this case is about its file.
  load_profile "$PROFILE"
  require_sandbox_context "$KCTX" 2>/dev/null
  kc delete runtimeclasses.node.k8s.io "$APP" --ignore-not-found --wait=true >&2 || rem_result error "" "$APP could not be deleted on $CURRENT_VERSION"
fi
case "$(rem_phase)" in
  after) asked="$TARGET_PROFILE" version="$TARGET_VERSION" ;;
  *) asked="$PROFILE" version="$CURRENT_VERSION" ;;
esac
load_profile "$asked"
require_sandbox_context "$KCTX"
[ -f "${KP_REM_FILE:-}" ] || rem_result error "" "KP_REM_FILE names no file"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c06-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

if kc apply --dry-run=server --validate=strict -f "$(kp_native_path "$KP_REM_FILE")" -o name >"$TMP/out" 2>"$TMP/err"; then
  rem_result pass "" "Kubernetes $version takes the file: $(tr -d '\r' <"$TMP/out" | head -n 1)" "asked=$version"
fi
if [ "$(rem_tool classify "$(kp_native_path "$TMP/err")" | tr -d '\r')" = unreachable ]; then
  rem_result error "" "Kubernetes $version did not answer: $(rem_first_line "$TMP/err")"
fi
rem_result fail refused_by_target "Kubernetes $version refuses the file: $(rem_first_line "$TMP/err")" "final:=true" "asked=$version"
