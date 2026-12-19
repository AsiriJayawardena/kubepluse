#!/usr/bin/env bash
# S14 evidence into the directory given as $1. The runner calls it before the action (artifacts/pre)
# and after the impact window (artifacts/post).
#   pre:  Kubernetes state, core metrics, deployed KubePulse images; then starts the incident watcher
#         (scenarios/lib/kpcore.py watch), which appends a `detect` event when the incident opens
#   post: Kubernetes state; then the ground-truth check (kpcore.py check), which waits for the end
#         of the incident window, stops the watcher and writes <run>/ground-truth.json
# Standalone (no runner) only the evidence is collected.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
PHASE="$(basename "$OUT")"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }
rc=0 # 1 when the watcher or the ground-truth check could not run (a run error for the runner)

kc -n "$S14_NAMESPACE" get deployment,replicaset,pods -o wide >"$OUT/workload.txt" 2>>"$OUT/errors.txt" || note "get workload failed"
kc -n "$S14_NAMESPACE" get deployment "$S14_DEPLOYMENT" -o yaml >"$OUT/deployment.yaml" 2>>"$OUT/errors.txt" || note "get deployment failed"
kc -n "$S14_NAMESPACE" get pods -o yaml >"$OUT/pods.yaml" 2>>"$OUT/errors.txt" || note "get pods failed"
kc -n "$S14_NAMESPACE" get events --sort-by=.lastTimestamp >"$OUT/events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
curl -fsS --max-time 10 "http://127.0.0.1:$S14_REGISTRY_PORT/v2/s14-web/tags/list" >"$OUT/registry-tags.json" 2>>"$OUT/errors.txt" || note "registry tags failed"
kpcore metrics >"$OUT/core-metrics.json" 2>>"$OUT/errors.txt" || note "core metrics failed"

if [ -n "${KP_RUN_DIR:-}" ] && [ -n "${KP_MODE:-}" ]; then
  entity="apps/Deployment/$S14_NAMESPACE/$S14_DEPLOYMENT"
  if [ "$KP_MODE" = fault ]; then
    case "$S14_VARIANT" in
      A) expect=image_pull bad_tag="$S14_MISSING_TAG" ;;
      *) expect=crash_loop bad_tag="$S14_CRASH_TAG" ;;
    esac
  else
    expect="" bad_tag="$S14_GOOD_TAG"
  fi
  case "$PHASE" in
    pre)
      kp_kubepulse_images "$OUT/kubepulse-images.tsv" || note "KubePulse images failed"
      max_s=$((IMPACT_TIMEOUT_S + POST_IMPACT_OBSERVE_S + INCIDENT_WINDOW_S + 300))
      kpcore_watch_start "$KP_MODE" "$expect" "$entity" "$max_s" || {
        note "incident watcher did not start"
        rc=1
      }
      ;;
    post)
      analysis_flag=""
      if [ "$KP_MODE" = fault ] && [ "$S14_VARIANT" = A ] && [ "$S14_ANALYSIS" = 1 ]; then analysis_flag="--analysis"; fi
      # shellcheck disable=SC2086 # analysis_flag is empty or one flag
      kpcore check --run-dir "$KP_RUN_DIR" --scenario S14 --mode "$KP_MODE" --variant "$S14_VARIANT" \
        --window-s "$INCIDENT_WINDOW_S" --namespace "$S14_NAMESPACE" --selector "$S14_SELECTOR" \
        --deployment "$S14_DEPLOYMENT" --container "$S14_CONTAINER" --bad-tag "$bad_tag" \
        --good-image "$S14_IMAGE_REPO:$S14_GOOD_TAG" $analysis_flag \
        >"$OUT/ground-truth-check.out" 2>"$OUT/ground-truth-check.log" || {
        note "ground-truth check failed (see ground-truth-check.log)"
        rc=1
      }
      log "ground truth: $(tr -d '\r' <"$OUT/ground-truth-check.out" 2>/dev/null)"
      ;;
  esac
fi
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
exit "$rc"
