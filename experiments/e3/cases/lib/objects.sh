# shellcheck shell=bash
# experiments/e3/cases/lib/objects.sh: the setup of a case that only needs its objects in a cluster, because no
# change is tried on it. Source it after lib/case.sh.

# case_objects CASE_DIR NAMESPACE: the cluster, the case's manifests, and every Deployment of the namespace
# rolled out.
case_objects() {
  local dir="$1" ns="$2" file app
  bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
  for file in "$dir"/manifests/*.yaml; do
    kc apply -f "$(kp_native_path "$file")"
  done
  for app in $(kc -n "$ns" get deployments -o name | tr -d '\r'); do
    kc -n "$ns" rollout status "$app" --timeout="${SETUP_TIMEOUT_S}s"
  done
}
