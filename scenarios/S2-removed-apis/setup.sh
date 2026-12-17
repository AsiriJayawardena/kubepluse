#!/usr/bin/env bash
# S2 setup (docs/specs/scenarios.md, S2): the 1.24 source cluster, the 1.25 target cluster, namespace
# s2 on both, and the manifests applied to the source with `kubectl apply` (client-side, so managedFields
# and the last-applied annotation record the apiVersion the client used). Control runs apply the same
# objects at current API versions (manifests-current/). Idempotent.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S2-removed-apis/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S2-removed-apis/lib-s2.sh
. "$SCENARIO_DIR/lib-s2.sh"
KP_LOG_TAG=S2-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

# ------------------------------------------------------------------ 0. clusters
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
# The target cluster: a fresh one for every reported run (the runner checks the source cluster only).
# In a subshell: load_profile overwrites PROFILE, and loading the target at top level made the next
# `load_profile "$PROFILE"` load the target again, so the 1.24 manifests were applied to the 1.25
# cluster and setup failed on batch/v1beta1 CronJob (results/scenarios/S2-removed-apis/fault-1).
(
  load_profile "$TARGET_PROFILE"
  require_sandbox_context "$KCTX"
  if kind_cluster_exists && [ "${KP_REUSE_TARGET:-}" != 1 ]; then
    die "target cluster $CLUSTER_NAME already exists. Reported runs start on fresh clusters: run testbed/down.sh $TARGET_PROFILE first (or KP_REUSE_TARGET=1 for development)."
  fi
  bash "$KP_ROOT/testbed/up.sh" "$TARGET_PROFILE"
  log "target-version cluster $CLUSTER_NAME ready"
)
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
[ "$PROFILE" = "${S2_PROFILE:-single-v1-24}" ] || die "internal: source profile changed to $PROFILE"

# ------------------------------------------------------------------ 1. namespace s2 on both clusters
# The target needs it so that namespaced objects can be dry-run applied there. In control runs the
# namespace carries the Pod Security Admission label that replaces the PodSecurityPolicy.
for p in "$PROFILE" "$TARGET_PROFILE"; do
  (
    load_profile "$p"
    require_sandbox_context "$KCTX"
    kc create namespace "$S2_NAMESPACE" --dry-run=client -o yaml | kc apply -f - >/dev/null
    if [ "${KP_MODE:-fault}" = control ]; then
      kc label namespace "$S2_NAMESPACE" pod-security.kubernetes.io/enforce=baseline --overwrite
    fi
  )
done

# ------------------------------------------------------------------ 2. the objects, on the source
mdir="$(s2_manifest_dir)"
log "applying $(basename "$mdir")/ to $KCTX (KP_MODE=${KP_MODE:-fault})"
for f in "$mdir"/*.yaml; do
  kc apply -f "$(kp_native_path "$f")"
done
printf 'source\n' >"$(s2_state_file)"

# ------------------------------------------------------------------ 3. healthy
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
log "S2 precondition ready on $KCTX (target $TARGET_PROFILE)"
