#!/usr/bin/env bash
# S7 setup (docs/specs/scenarios.md, S7): testbed, KubePulse ready (metrics store, incident loop, no
# rollout watched), no open oom incident, then a fresh namespace s7 with the allocator holding
# $S7_HEALTHY_MIB MiB under its 64Mi limit, and verify.sh healthy. Idempotent: an old namespace s7
# (an interrupted run) is deleted first, so the pod starts without OOM history.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
RUN_DIR="$(kp_run_dir)"
mkdir -p "$RUN_DIR/artifacts"

created=false
kind_cluster_exists || created=true
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
if [ "$created" = true ]; then kp_mark_cluster_created; fi
kp_ensure_kubepulse "$created"
kpcore_token_note

metric() { kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - "$1" "" | tr -d '\r'; }
case "$(metric metrics.metrics_store_up)" in 1 | 1.0) ;; *) die "core's metrics store is not up: detectors cannot score" ;; esac
case "$(metric metrics.rollouts_active)" in
  0 | 0.0) ;;
  *) die "core is watching a rollout: S7 checks that nothing is attributed to an upgrade, so it needs none" ;;
esac
# An oom incident from an earlier run must have resolved, or the new signals would merge into it;
# and past its re-open window, so the fault opens a new incident.
kp_wait_entity_gap S7
ENTITY="apps/Deployment/$S7_NAMESPACE/$S7_DEPLOYMENT"
no_open() { kp_no_open_incident "$ENTITY" oom; }
resolve_min="$(kp_incident_setting resolveAfterMinutes 10)"
if ! no_open; then
  log "an incident is open on $ENTITY (or, without the token, an oom incident anywhere); waiting up to $((resolve_min * 60 + 120))s for it to resolve"
  wait_until $((resolve_min * 60 + 120)) 15 no_open || die "an incident is still open on $ENTITY"
fi

if kc get namespace "$S7_NAMESPACE" >/dev/null 2>&1; then
  log "namespace $S7_NAMESPACE exists (an interrupted run?); deleting it for a fresh pod"
  kc delete namespace "$S7_NAMESPACE" --wait=true --timeout=180s
fi
kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s7.yaml")"
kc -n "$S7_NAMESPACE" rollout status "deployment/$S7_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}
kc -n "$S7_NAMESPACE" logs "deployment/$S7_DEPLOYMENT" --tail=5 >"$RUN_DIR/artifacts/s7-setup-logs.txt" 2>&1 || true
kp_kubepulse_images "$RUN_DIR/artifacts/kubepulse-images.tsv"
log "S7 precondition ready on $KCTX: s7-mem holds $S7_HEALTHY_MIB MiB under a 64Mi limit"
