#!/usr/bin/env bash
# S8 setup (docs/specs/scenarios.md, S8): testbed, KubePulse ready (incident loop, no rollout
# watched), no open probe_failure incident and the re-open gap since the last S8 fault, then a fresh
# namespace s8 with Deployment s8-web v1 (3 replicas) all available, and verify.sh healthy.
# Idempotent: an old namespace s8 (an interrupted run) is deleted first.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S8-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S8-bad-app-rollout/lib-s8.sh
. "$SCENARIO_DIR/lib-s8.sh"
RUN_DIR="$(kp_run_dir)"
mkdir -p "$RUN_DIR/artifacts"

created=false
kind_cluster_exists || created=true
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
if [ "$created" = true ]; then kp_mark_cluster_created; fi
kp_ensure_kubepulse "$created"
kpcore_token_note

case "$(kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - metrics.rollouts_active "" | tr -d '\r')" in
  0 | 0.0) ;;
  *) die "core is watching a rollout: S8 checks that nothing is attributed to an upgrade, so it needs none" ;;
esac
kp_wait_entity_gap S8
ENTITY="apps/Deployment/$S8_NAMESPACE/$S8_DEPLOYMENT"
no_open() { kp_no_open_incident "$ENTITY" probe_failure; }
resolve_min="$(kp_incident_setting resolveAfterMinutes 10)"
if ! no_open; then
  log "an incident is open on $ENTITY (or, without the token, a probe_failure incident anywhere); waiting up to $((resolve_min * 60 + 120))s for it to resolve"
  wait_until $((resolve_min * 60 + 120)) 15 no_open || die "an incident is still open on $ENTITY"
fi

if kc get namespace "$S8_NAMESPACE" >/dev/null 2>&1; then
  log "namespace $S8_NAMESPACE exists (an interrupted run?); deleting it"
  kc delete namespace "$S8_NAMESPACE" --wait=true --timeout=180s
fi
s8_render "$S8_GOOD_VERSION" "$S8_PORT" "$RUN_DIR/artifacts/s8-deployment-$S8_GOOD_VERSION.yaml"
kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s8-base.yaml")"
kc apply -f "$(kp_native_path "$RUN_DIR/artifacts/s8-deployment-$S8_GOOD_VERSION.yaml")"
kc -n "$S8_NAMESPACE" rollout status "deployment/$S8_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
kp_kubepulse_images "$RUN_DIR/artifacts/kubepulse-images.tsv"
log "S8 precondition ready on $KCTX: s8-web $S8_GOOD_VERSION, $S8_REPLICAS replicas available"
