# shellcheck shell=bash
# experiments/e3/cases/lib/target.sh: a second cluster of the target version, for a change that only a new
# version of Kubernetes makes. The case's objects are created there as they are on the first cluster at that
# moment, with or without a fix. Source it after scenario.env, which sets TARGET_PROFILE.

CASE_COPY_TOOL="$KP_ROOT/experiments/e3/cases/lib/copy_tool.py"

# case_on_target CMD...: run CMD with the target version's profile loaded, so that kc reaches that cluster.
case_on_target() {
  (
    load_profile "$TARGET_PROFILE"
    require_sandbox_context "$KCTX" 2>/dev/null
    "$@"
  )
}

# case_target_up: make the cluster of the target version. remediate.sh claims only the first cluster of its lane.
# The second has the same lane in its name, so one that exists is left over from an interrupted run of the lane.
# Outside a lane an existing cluster is never touched.
case_target_up() { case_on_target _case_target_up; }
_case_target_up() {
  if kind_cluster_exists; then
    case "${KP_CLUSTER_SUFFIX:-}" in fix[1-9]) ;; *) die "cluster $CLUSTER_NAME exists already; it is left alone" ;; esac
    log "deleting $CLUSTER_NAME, left over from an interrupted run of this lane"
    bash "$KP_ROOT/testbed/down.sh" "$PROFILE" || die "cannot delete $CLUSTER_NAME"
  fi
  bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
}

# case_target_copy NAMESPACE KINDS: create the namespace and its objects of these kinds on the target cluster.
case_target_copy() {
  local ns="$1" kinds="$2"
  case_on_target kc create namespace "$ns" || return 1
  kc -n "$ns" get "$kinds" -o json | kp_py "$CASE_COPY_TOOL" | case_on_target kc create -f -
}

# case_both_down: delete both clusters, for a case's remediate/cleanup.sh.
case_both_down() {
  local rc=0
  bash "$KP_ROOT/testbed/down.sh" "$PROFILE" || rc=1
  case_on_target bash "$KP_ROOT/testbed/down.sh" "$TARGET_PROFILE" || rc=1
  return "$rc"
}
