#!/usr/bin/env bash
# S15 evidence into the directory given as $1. The runner calls it before the action (artifacts/pre)
# and after the impact window (artifacts/post, while the node is still down in a fault run).
#   pre:  nodes, pods, agent Leases, NodeReports, the agents' probe metrics, core metrics; then starts
#         the incident watcher (scenarios/lib/kpcore.py watch)
#   post: the same evidence; then the ground-truth check (kpcore.py check --scenario S15), which waits
#         for the end of the incident window, reads the running nodes' probe ratios, stops the
#         watcher and writes <run>/ground-truth.json
# Standalone (no runner) only the evidence is collected.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
PHASE="$(basename "$OUT")"
NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }
rc=0 # 1 when the watcher or the ground-truth check could not run (a run error for the runner)

kc get nodes -o wide >"$OUT/nodes.txt" 2>>"$OUT/errors.txt" || note "get nodes failed"
kc get node "$NODE" -o yaml >"$OUT/node.yaml" 2>>"$OUT/errors.txt" || note "get node failed"
kc get pods -A -o wide >"$OUT/pods.txt" 2>>"$OUT/errors.txt" || note "get pods failed"
kc -n "$KP_AGENT_NAMESPACE" get leases -o yaml >"$OUT/agent-leases.yaml" 2>>"$OUT/errors.txt" || note "get leases failed"
kc get nodereports.kubepulse.example.io -o wide >"$OUT/nodereports.txt" 2>>"$OUT/errors.txt" || note "get nodereports failed"
kc get events -A --sort-by=.lastTimestamp >"$OUT/events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
for n in $(kind_nodes); do
  if kp_container_running "$n"; then
    docker exec "$n" curl -s --max-time 5 "http://127.0.0.1:$S15_AGENT_METRICS_PORT/metrics" 2>/dev/null |
      grep -E '^kubepulse_(probe_success_ratio|agent_heartbeat)' >"$OUT/agent-probes-$n.txt" || note "agent metrics on $n failed"
  else
    printf 'container not running\n' >"$OUT/agent-probes-$n.txt"
  fi
done
kpcore metrics >"$OUT/core-metrics.json" 2>>"$OUT/errors.txt" || note "core metrics failed"

if [ -n "${KP_RUN_DIR:-}" ] && [ -n "${KP_MODE:-}" ]; then
  if [ "$KP_MODE" = fault ]; then expect=node_down entity="/Node//$NODE"; else expect="" entity=""; fi
  case "$PHASE" in
    pre)
      kp_kubepulse_images "$OUT/kubepulse-images.tsv" || note "KubePulse images failed"
      max_s=$((IMPACT_TIMEOUT_S + POST_IMPACT_OBSERVE_S + INCIDENT_WINDOW_S + S15_MAINT_WAIT_S + S15_DRAIN_TIMEOUT_S + 300))
      kpcore_watch_start "$KP_MODE" "$expect" "$entity" "$max_s" \
        --agent-cluster "$CLUSTER_NAME" --agent-port "$S15_AGENT_METRICS_PORT" || {
        note "incident watcher did not start"
        rc=1
      }
      ;;
    post)
      kpcore check --run-dir "$KP_RUN_DIR" --scenario S15 --mode "$KP_MODE" \
        --window-s "$INCIDENT_WINDOW_S" --namespace "$S15_NAMESPACE" --selector "$S15_SELECTOR" \
        --node "$NODE" --cluster "$CLUSTER_NAME" --agent-port "$S15_AGENT_METRICS_PORT" \
        --agent-namespace "$KP_AGENT_NAMESPACE" --heartbeat-s "$S15_AGENT_HEARTBEAT_S" \
        --silent-within-s "$S15_SILENT_WITHIN_S" \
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
