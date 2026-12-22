#!/usr/bin/env bash
# S7 evidence into the directory given as $1. The runner calls it before the action (artifacts/pre)
# and after the impact window (artifacts/post, with the fault still in place).
#   pre:  the workload, its pods, ConfigMap and Events, node conditions, core metrics; then starts
#         the runtime watcher (scenarios/lib/kpruntime.py watch), which records detections and
#         incidents
#   post: the same evidence; then the ground-truth check (kpruntime.py check --scenario S7), which
#         waits for the end of the detection window, stops the watcher and writes
#         <run>/ground-truth.json
# Standalone (no runner) only the evidence is collected.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
PHASE="$(basename "$OUT")"
ENTITY="apps/Deployment/$S7_NAMESPACE/$S7_DEPLOYMENT"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }
rc=0 # 1 when the watcher or the ground-truth check could not run (a run error for the runner)

kc -n "$S7_NAMESPACE" get deployment,replicaset,pods -o wide >"$OUT/workload.txt" 2>>"$OUT/errors.txt" || note "get workload failed"
kc -n "$S7_NAMESPACE" get pods -o yaml >"$OUT/pods.yaml" 2>>"$OUT/errors.txt" || note "get pods failed"
kc -n "$S7_NAMESPACE" get configmap "$S7_CONFIGMAP" -o yaml >"$OUT/configmap.yaml" 2>>"$OUT/errors.txt" || note "get configmap failed"
kc -n "$S7_NAMESPACE" get events --sort-by=.lastTimestamp >"$OUT/events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
kc -n "$S7_NAMESPACE" logs "deployment/$S7_DEPLOYMENT" --tail=20 >"$OUT/logs.txt" 2>&1 || true
kc -n "$S7_NAMESPACE" logs "deployment/$S7_DEPLOYMENT" --previous --tail=20 >"$OUT/logs-previous.txt" 2>&1 || true
kc get nodes -o custom-columns='NAME:.metadata.name,MEMORYPRESSURE:.status.conditions[?(@.type=="MemoryPressure")].status,READY:.status.conditions[?(@.type=="Ready")].status' \
  >"$OUT/nodes.txt" 2>>"$OUT/errors.txt" || note "get nodes failed"
kpcore metrics >"$OUT/core-metrics.json" 2>>"$OUT/errors.txt" || note "core metrics failed"

if [ -n "${KP_RUN_DIR:-}" ] && [ -n "${KP_MODE:-}" ]; then
  case "$PHASE" in
    pre)
      kp_kubepulse_images "$OUT/kubepulse-images.tsv" || note "KubePulse images failed"
      max_s=$((IMPACT_TIMEOUT_S + POST_IMPACT_OBSERVE_S + DETECT_WINDOW_S + 600))
      kpruntime_watch_start "$KP_MODE" "$max_s" --expect-modes baseline --expect-features pod_restart_rate,oom_kills_rate,container_restarts_max \
        --expect-incident-types oom --expect-incident-entity "$ENTITY" || {
        note "runtime watcher did not start"
        rc=1
      }
      ;;
    post)
      kpruntime check --run-dir "$KP_RUN_DIR" --scenario S7 --mode "$KP_MODE" --window-s "$DETECT_WINDOW_S" \
        --incident-window-s "$INCIDENT_WINDOW_S" --namespace "$S7_NAMESPACE" --selector "$S7_SELECTOR" \
        --deployment "$S7_DEPLOYMENT" --configmap "$S7_CONFIGMAP" \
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
