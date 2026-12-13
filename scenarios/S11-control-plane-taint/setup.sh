#!/usr/bin/env bash
# S11 setup (docs/specs/scenarios.md, S11): plain 1.23 cluster whose control-plane node carries
# the legacy master taint, and DaemonSet s11-agent that tolerates only that taint. Idempotent.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S11-control-plane-taint/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S11-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
MANIFESTS="$(kp_native_path "$SCENARIO_DIR/manifests")"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"

# kubeadm 1.23 taints control-plane nodes with the legacy master taint. Check that the kind node
# really carries it (the KB entry's nodes_with_taint depends on it); add it only if it is missing.
cp_taints="$(kc get nodes -l "$CP_SELECTOR" -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{range .spec.taints[*]}{.key}{":"}{.effect}{" "}{end}{"\n"}{end}' | tr -d '\r')"
log "control-plane taints before setup: $cp_taints"
if ! printf '%s\n' "$cp_taints" | grep -q "$OLD_TAINT_KEY:NoSchedule"; then
  warn "the kind control-plane node does not carry $OLD_TAINT_KEY:NoSchedule; adding it (deviation recorded in README)"
  kc taint nodes -l "$CP_SELECTOR" "$OLD_TAINT_KEY:NoSchedule" --overwrite
fi

kc apply -f "$MANIFESTS/s11.yaml"
kc -n "$S11_NAMESPACE" rollout status ds/s11-agent --timeout="${SETUP_TIMEOUT_S}s"

verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
log "S11 precondition ready on $KCTX"
