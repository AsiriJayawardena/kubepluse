#!/usr/bin/env bash
# S6 setup (docs/specs/scenarios.md, S6): testbed, then Deployment s6-critical (1 replica,
# pinned to one worker) with a PDB minAvailable: 1. Idempotent.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S6-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
MANIFESTS="$(kp_native_path "$SCENARIO_DIR/manifests")"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"

# Two workers: the first (by name) gets the pod, the second stays free for the control drain.
workers="$(kc get nodes -l '!node-role.kubernetes.io/control-plane' -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | tr -d '\r' | sort)"
pinned="$(printf '%s\n' "$workers" | sed -n 1p)"
free="$(printf '%s\n' "$workers" | sed -n 2p)"
[ -n "$pinned" ] && [ -n "$free" ] || die "S6 needs two worker nodes, found: $(printf '%s' "$workers" | tr '\n' ' ')"
log "pod node: $pinned, free node: $free"
kc label node "$pinned" "$S6_PIN_LABEL=true" --overwrite
kc label node "$free" "$S6_FREE_LABEL=true" --overwrite

kc apply -f "$MANIFESTS/s6.yaml"
kc -n "$S6_NAMESPACE" rollout status deploy/s6-critical --timeout="${SETUP_TIMEOUT_S}s"

verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
log "S6 precondition ready on $KCTX"
