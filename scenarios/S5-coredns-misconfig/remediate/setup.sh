#!/usr/bin/env bash
# S5, setup for the remediation harness: the cluster, the probes and the saved Corefile that inject.sh needs,
# without KubePulse. The scenario's own setup.sh needs KubePulse's metrics store.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-rem-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
mkdir -p "$(kp_scn_cache_dir)" "$(kp_run_dir)/artifacts"
SAVED="$(s5_saved_corefile)"
s5_current_corefile kc "$SAVED" || die "cannot read the coredns ConfigMap"
s5_pristine "$SAVED" || die "the Corefile is not the expected kubeadm one ($SAVED)"
cp "$SAVED" "$(kp_run_dir)/artifacts/corefile.orig"

kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s5-probe.yaml")"
kc -n "$S5_NAMESPACE" rollout status daemonset/s5-probe --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
log "S5 is ready for a fix on $KCTX"
