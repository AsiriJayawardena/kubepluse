#!/usr/bin/env bash
# testbed/tests/remediate.sh: scenarios/remediate.sh and scenarios/remediate-matrix.sh from start to end,
# against a stand-in cluster (fake_kubectl.py). No Docker, no Kubernetes. The scripts run in a throwaway
# copy of the repository tree with two small scenarios: T1 breaks an app before the fix, T2 after it.
# The rules behind the verdict are tested in core/tests/testbed/test_remediate_tool.py.
# Run: make test-testbed   (or bash testbed/tests/remediate.sh)
set -uo pipefail

ROOT_POSIX="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$ROOT_POSIX/testbed/lib.sh"
[ -n "${KP_PY:-}" ] || {
  echo "no working Python 3.8+; cannot run the tests" >&2
  exit 1
}
unset KUBEPULSE_SANDBOX_CONTEXTS KIND_BIN KP_CLUSTER_SUFFIX

TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-rem-tests.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
PASS=0
FAIL=0
ok() {
  PASS=$((PASS + 1))
  printf '  ok    %s\n' "$1"
}
nok() {
  FAIL=$((FAIL + 1))
  printf '  FAIL  %s\n' "$1"
  printf '%s\n' "${2:-}" | sed 's/^/        /' | tail -n 25
}

# ------------------------------------------------------------------ the tree
T="$TMP/repo"
mkdir -p "$T/testbed/profiles" "$T/testbed/assets" "$T/scenarios/lib" "$TMP/bin" "$TMP/state" "$TMP/out"
cp "$ROOT_POSIX/testbed/lib.sh" "$ROOT_POSIX/testbed/kpjson.py" "$T/testbed/"
cp "$ROOT_POSIX/scenarios/remediate-matrix.sh" "$T/scenarios/"
cp "$ROOT_POSIX/scenarios/lib/kpremediate.sh" "$ROOT_POSIX/scenarios/lib/remediate_tool.py" "$T/scenarios/lib/"
# Only the waits are shorter than in the real script.
sed -e 's/^BASELINE_HOLD_S=[0-9]*/BASELINE_HOLD_S=0/' -e 's/^SETTLE_WAIT_S=[0-9]*/SETTLE_WAIT_S=15/' \
  -e 's/^END_WAIT_S=[0-9]*/END_WAIT_S=15/' -e 's/^SAMPLE_GAP_S=[0-9]*/SAMPLE_GAP_S=0/' \
  -e 's/^RETRY_S=[0-9]*/RETRY_S=0/' "$ROOT_POSIX/scenarios/remediate.sh" >"$T/scenarios/remediate.sh"
[ "$(diff "$ROOT_POSIX/scenarios/remediate.sh" "$T/scenarios/remediate.sh" | grep -c '^>')" = 5 ] ||
  nok "the copy differs from the real script in the five waits only"
printf 'kind: Cluster\n' >"$T/testbed/assets/kind.yaml"
printf 'KIND_CONFIG=testbed/assets/kind.yaml\nKIND_IMAGE=kindest/node:v1.0.0@sha256:00\nCNI=default\n' >"$T/testbed/profiles/good.env"

FAKE_STATE_DIR="$(kp_native_path "$TMP/state")"
FAKE_KUBECTL="$(kp_native_path "$ROOT_POSIX/testbed/tests/fake_kubectl.py")"
export FAKE_STATE_DIR FAKE_KUBECTL
cat >"$TMP/bin/kubectl" <<'SH'
#!/usr/bin/env bash
exec "$KP_PY" "$FAKE_KUBECTL" "$@"
SH
cat >"$TMP/bin/kind" <<'SH'
#!/usr/bin/env bash
if [ "$1 ${2:-}" = "get clusters" ]; then cat "$FAKE_CLUSTERS" 2>/dev/null; else echo "kind v0.0.0 fake"; fi
SH
printf '#!/usr/bin/env bash\necho 1.0.0\n' >"$TMP/bin/docker"
cp "$TMP/bin/docker" "$TMP/bin/helm"
chmod +x "$TMP/bin"/*
export PATH="$TMP/bin:$PATH" FAKE_CLUSTERS="$TMP/clusters"

# scenario ID SLUG TIMELINE FAULT NO_FIX_CODE
scenario() {
  local d="$T/scenarios/$2"
  mkdir -p "$d/remediate" "$d/fixes"
  printf 'SCENARIO_ID=%s\nPROFILE=good\nIMPACT_TIMEOUT_S=6\n' "$1" >"$d/scenario.env"
  printf 'REM_TIMELINE=%s\nREM_MODE=recover\nREM_HOLD_S=0\nREM_RECOVERY_S=15\nREM_SETTLE_HOLD_S=0\nREM_POLL_S=0\nREM_NO_FIX_CODE=%s\n' \
    "$3" "$5" >"$d/remediate/remediate.env"
  local head='#!/usr/bin/env bash
set -uo pipefail
D="$(cd "$(dirname "$0")" && pwd)"
while [ ! -f "$D/scenario.env" ]; do D="$(dirname "$D")"; done
. "$D/../../testbed/lib.sh"
. "$D/scenario.env"
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d)"
trap '"'"'rm -rf "$TMP"'"'"' EXIT'
  printf '%s\nkc fake-create\n' "$head" >"$d/setup.sh"
  printf '%s\nkc fake-set %s\n[ "${FAKE_SILENT:-0}" = 0 ] || : >"$FAKE_STATE_DIR/$KCTX.down"\n' "$head" "$4" >"$d/inject.sh"
  printf '%s\nrem_workload "$TMP" Deployment/shop/web\n' "$head" | tee "$d/verify.sh" >"$d/remediate/check.sh"
  printf '%s\nrm -f "$FAKE_STATE_DIR/$KCTX".*\n' "$head" >"$d/remediate/cleanup.sh"
}
TARGET='{"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}'
# fix FILE VALUE-PATH VALUE EXPECT
fix() {
  printf '{"patch": {"format": "json-patch", "target": %s, "body": [{"op": "replace", "path": "/spec/template/spec/containers/0/%s", "value": "%s"}]}, "expect": %s}\n' \
    "$TARGET" "$2" "$3" "$4" >"$1"
}
undo() { # FILE REPLICA_SET REVISION
  printf '{"patch": null, "rollout_undo": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web", "replica_set": %s, "to_revision": %s}, "expect": {"right": true, "why": "x"}}\n' \
    "$2" "$3" >"$1"
}
RIGHT='{"right": true, "why": "x"}'
scenario T1 T1-app after_fault image=web:bad rollout_incomplete
fix "$T/scenarios/T1-app/fixes/right.json" image web:2 "$RIGHT"
fix "$T/scenarios/T1-app/fixes/wrong-same-image.json" image web:bad '{"right": false, "part": "survived", "code": "rollout_incomplete", "why": "x"}'
undo "$T/scenarios/T1-app/fixes/right-earlier-version.json" null 1
scenario T2 T2-zone before_fault zone=b rollout_incomplete
fix "$T/scenarios/T2-zone/fixes/right.json" env/0/value a,b "$RIGHT"
fix "$T/scenarios/T2-zone/fixes/wrong-too-early.json" env/0/value b '{"right": false, "part": "nothing_smaller", "code": "pods_lost", "why": "x"}'
undo "$TMP/by-name.json" '"web-1"' 9
undo "$TMP/unknown.json" '"web-7"' 1

# ------------------------------------------------------------------ the runs
# run NAME LANE ARGS...: one run in the background; its output and exit code in $TMP/out.
run() {
  local name="$1" lane="$2"
  shift 2
  (
    env "${EXTRA:-KP_NOTHING=1}" bash "$T/scenarios/remediate.sh" "$@" --lane "$lane" --run-id "$name" >"$TMP/out/$name.txt" 2>"$TMP/out/$name.err"
    printf '%s\n' "$?" >"$TMP/out/$name.rc"
  ) &
}
# expect NAME EXIT-CODE TEXT [TEXT ...]: how the run ended, and what the verdict or the log says.
expect() {
  local name="$1" want="$2" rc text all
  shift 2
  rc="$(cat "$TMP/out/$name.rc" 2>/dev/null)"
  all="$(cat "$TMP/out/$name.txt" "$TMP/out/$name.err" 2>/dev/null)"
  if [ "$rc" != "$want" ]; then
    nok "$name: exit $want" "exit $rc
$all"
    return
  fi
  for text in "$@"; do
    case "$all" in *"$text"*) ;; *)
      nok "$name: says \"$text\"" "$all"
      return
      ;;
    esac
  done
  ok "$name (exit $want)"
}
fixes="$T/scenarios/T1-app/fixes"
printf '\n1. an incident: the fix comes after the change\n'
run t1-no-fix 1 T1 --no-fix
run t1-right 2 T1 "$fixes/right.json"
run t1-wrong 3 T1 "$fixes/wrong-same-image.json"
wait
expect t1-no-fix 0 "without a fix the scenario fails, as it must" "rollout_incomplete"
expect t1-right 0 "applied           true" "survived          true" "right             true"
expect t1-wrong 1 "survived          false" "rollout_incomplete" "right             false"

printf '\n2. back to an earlier version\n'
run t1-by-revision 1 T1 "$fixes/right-earlier-version.json"
run t1-by-name 2 T1 "$TMP/by-name.json"
run t1-unknown 3 T1 "$TMP/unknown.json"
wait
expect t1-by-revision 0 "going back to revision 1 (web-1)" "right             true"
expect t1-by-name 0 "going back to revision 1 (web-1)" "right             true"
expect t1-unknown 3 "no_such_revision: web has no earlier version web-7" "right             not measured"

printf '\n3. an upgrade: the fix comes before the change\n'
run t2-no-fix 1 T2 --no-fix
run t2-right 2 T2 "$T/scenarios/T2-zone/fixes/right.json"
run t2-wrong 3 T2 "$T/scenarios/T2-zone/fixes/wrong-too-early.json"
wait
expect t2-no-fix 0 "without a fix the scenario fails, as it must"
expect t2-right 0 "nothing_smaller   true" "survived          true" "right             true"
expect t2-wrong 1 "nothing_smaller   false" "pods_lost" "right             false"

printf '\n4. trouble\n'
# The first round of the matrix (section 5) runs beside these, in its own lane.
matrix() {
  bash "$T/scenarios/remediate-matrix.sh" --id m1 --lane 5 --only no-fix --only wrong-same-image T1 >"$TMP/out/$1.txt" 2>"$TMP/out/$1.err"
  printf '%s\n' "$?" >"$TMP/out/$1.rc"
}
matrix matrix-first &
EXTRA=FAKE_REFUSE_PATCH=1 run t1-refused 1 T1 "$fixes/right.json"
EXTRA=FAKE_SILENT=1 run t1-silent 2 T1 "$fixes/right.json"
wait
expect t1-refused 1 "applied           false" "refused" "right             false"
expect t1-silent 3 "right             not measured"
printf 'kubepulse-good-fix4\n' >"$TMP/clusters"
run t1-foreign 4 T1 "$fixes/right.json"
wait
expect t1-foreign 2 "no run of this harness created it"
rm -f "$TMP/clusters"
left="$(find "$TMP/state" -type f | wc -l | tr -d ' ')"
if [ "$left" = 0 ]; then ok "every cluster was cleaned up"; else nok "every cluster was cleaned up" "$(ls "$TMP/state")"; fi

printf "\n5. the matrix\n"
expect matrix-first 0 "2 as expected, 0 not, 0 not measured" "| T1 | no-fix |" "| T1 | wrong-same-image |"
matrix matrix-again
expect matrix-again 0 "2 as expected, 0 not, 0 not measured" "wrong-same-image: measured before, kept"

printf '\n6. helpers of the hooks\n'
printf '{"state": "pass", "pods": ["web-1-a", "web-1-b"]}\n' >"$TMP/line"
names="$(
  # shellcheck source=scenarios/lib/kpremediate.sh
  . "$ROOT_POSIX/scenarios/lib/kpremediate.sh"
  for pod in $(rem_pods "$TMP/line"); do printf '<%s>' "$pod"; done
)"
if [ "$names" = "<web-1-a><web-1-b>" ]; then ok "rem_pods gives one name at a time"; else nok "rem_pods gives one name at a time" "$names"; fi

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
