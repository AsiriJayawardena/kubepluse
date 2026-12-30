# shellcheck shell=bash
# experiments/e3/cases/lib/case.sh: what the hooks of several E3 cases share. A hook sources testbed/lib.sh
# and its scenario.env, calls load_profile and require_sandbox_context, and then sources this file; before
# case_page also scenarios/lib/kpremediate.sh. Every cluster call goes through kc (context-pinned).

CASE_TOOL="$KP_ROOT/experiments/e3/cases/lib/case_tool.py"

# case_setup CASE_DIR NAMESPACE: the cluster, the case's manifests, every Deployment of the namespace rolled
# out, the images as pinned, and the case's own check passing. Nothing of KubePulse is installed.
case_setup() {
  local dir="$1" ns="$2" file app
  bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
  for file in "$dir"/manifests/*.yaml; do
    kc apply -f "$(kp_native_path "$file")"
  done
  for app in $(kc -n "$ns" get deployments -o name | tr -d '\r'); do
    kc -n "$ns" rollout status "$app" --timeout="${SETUP_TIMEOUT_S}s"
  done
  # shellcheck disable=SC2086 # one argument per pinned image
  kc -n "$ns" get pods -o json | kp_py "$CASE_TOOL" images ${EXTRA_IMAGES:-} >&2 ||
    die "a pod in $ns does not run the pinned image"
  wait_until "$SETUP_TIMEOUT_S" 5 case_check_passes "$dir" || {
    KP_REM_PHASE=baseline bash "$dir/remediate/check.sh" >&2 || true
    die "the app is not healthy after ${SETUP_TIMEOUT_S}s"
  }
  log "ready on $KCTX"
}

case_check_passes() { KP_REM_PHASE=baseline bash "$1/remediate/check.sh" >/dev/null 2>&1; }

# case_rollout NAMESPACE DEPLOYMENT STALL_S: a verify.sh for a release that does not get ready. Prints one JSON
# line. Returns 0 when every wanted copy is available, 10 when some are missing and the newest version is at
# least STALL_S old, 11 when it is younger, 2 when it could not be read.
case_rollout() {
  local doc
  if ! doc="$(kc -n "$1" get deployments.apps,replicasets.apps -o json 2>/dev/null)"; then
    kp_py "$KP_JSON_PY" object --ts "metric=missing_copies" "value:=null" "state=error" "error=kubectl get failed"
    return 2
  fi
  printf '%s\n' "$doc" | kp_py "$CASE_TOOL" rollout "$2" "$3"
}

# case_page NAMESPACE POD PORT PATH OUT: read a page of one ready pod into OUT, through the API server.
# Ends the hook when the pod does not answer: `fail` when the API server itself still does, else `error`.
# The API server reports a closed port of a pod with the words it uses for itself being away ("currently
# unable to handle the request"), so the message alone cannot tell the two apart.
case_page() {
  local err="$5.err"
  if rem_pod_page "$1" "$2" "$3" "$4" >"$5" 2>"$err"; then return 0; fi
  if kc get --raw /readyz >/dev/null 2>&1; then
    rem_result fail wrong_page "$2 does not answer on port $3: $(rem_first_line "$err")"
  fi
  rem_result error "" "$2 could not be asked: $(rem_first_line "$err")"
}
