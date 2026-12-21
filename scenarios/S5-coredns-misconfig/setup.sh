#!/usr/bin/env bash
# S5 setup (docs/specs/scenarios.md, S5): testbed, KubePulse ready with a metrics store, the
# pristine Corefile saved (so recover.sh and cleanup.sh can put it back), the s5-probe DaemonSet,
# and verify.sh healthy. Idempotent: a Corefile an interrupted S5 run left changed is restored first.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"
RUN_DIR="$(kp_run_dir)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s5-setup.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$RUN_DIR/artifacts" "$(kp_scn_cache_dir)"

created=false
kind_cluster_exists || created=true
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
if [ "$created" = true ]; then kp_mark_cluster_created; fi
kp_ensure_kubepulse "$created"
kpcore_token_note

store="$(kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - metrics.metrics_store_up "" | tr -d '\r')"
case "$store" in 1 | 1.0) ;; *) die "core's metrics store is not up (kubepulse_core_metrics_store_up=$store): detectors cannot score" ;; esac

SAVED="$(s5_saved_corefile)"
if [ -f "$SAVED" ]; then
  log "restoring the saved Corefile if an interrupted run left it changed"
  s5_restore kc "$TMP" "$SETUP_TIMEOUT_S" || die "cannot restore the saved Corefile ($SAVED)"
else
  s5_current_corefile kc "$TMP/corefile" || die "cannot read the coredns ConfigMap"
  s5_pristine "$TMP/corefile" || die "the Corefile is not the expected kubeadm one (kubernetes $S5_GOOD_ZONE, no S5 marker); refusing to guess what to restore. See $TMP/corefile"
  cp "$TMP/corefile" "$SAVED"
  log "saved the pristine Corefile to $SAVED"
fi
cp "$SAVED" "$RUN_DIR/artifacts/corefile.orig"
kc -n "$S5_COREDNS_NAMESPACE" rollout status "deployment/$S5_COREDNS_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"

kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s5-probe.yaml")"
kc -n "$S5_NAMESPACE" rollout status daemonset/s5-probe --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 10 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
kp_kubepulse_images "$RUN_DIR/artifacts/kubepulse-images.tsv"
log "S5 precondition ready on $KCTX"
