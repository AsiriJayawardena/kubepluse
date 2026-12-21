#!/usr/bin/env bash
# S4 evidence into the directory given as $1. The runner calls it before the action (artifacts/pre)
# and after the impact window (artifacts/post, with the fault still in place).
#   pre:  nodes (kubelet versions), the RolloutMonitor, probe pods, every node's S4 rule counters and
#         the agents' probe metrics, core metrics; then starts the runtime watcher
#         (scenarios/lib/kpruntime.py watch), which records detections and the recommendation
#   post: the same evidence; then the ground-truth check (kpruntime.py check --scenario S4), which
#         waits for the end of the detection window, stops the watcher and writes
#         <run>/ground-truth.json
# Standalone (no runner) only the evidence is collected.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/lib-s4.sh
. "$SCENARIO_DIR/lib-s4.sh"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
PHASE="$(basename "$OUT")"
NODE="$CLUSTER_NAME-$S4_NODE_SUFFIX"
MONITOR="$(cat "$(kp_scn_cache_dir)/s4-monitor" 2>/dev/null | tr -d '\r\n')"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }
rc=0 # 1 when the watcher or the ground-truth check could not run (a run error for the runner)

kc get nodes -o wide >"$OUT/nodes.txt" 2>>"$OUT/errors.txt" || note "get nodes failed"
kc get rolloutmonitors.kubepulse.example.io -o yaml >"$OUT/rolloutmonitors.yaml" 2>>"$OUT/errors.txt" || note "get rolloutmonitors failed"
kc -n "$S4_NAMESPACE" get pods -o wide >"$OUT/s4-pods.txt" 2>>"$OUT/errors.txt" || note "get s4 pods failed"
kc -n "$S4_CANARY_NAMESPACE" get pods -o wide >"$OUT/kubepulse-agent-pods.txt" 2>>"$OUT/errors.txt" || note "get agent pods failed"
for n in $(kind_nodes); do
  s4_rules_dump kp_node_exec "$n" >"$OUT/s4-rules-$n.txt" 2>>"$OUT/errors.txt" || note "iptables dump on $n failed"
  kp_node_exec "$n" curl -s --max-time 5 "http://127.0.0.1:9469/metrics" 2>/dev/null |
    grep -E '^kubepulse_probe_(success_ratio|failures_total)' >"$OUT/agent-probes-$n.txt" || note "agent metrics on $n failed"
done
kpcore metrics >"$OUT/core-metrics.json" 2>>"$OUT/errors.txt" || note "core metrics failed"
if [ -n "$MONITOR" ]; then
  kpruntime rollout --name "$MONITOR" >"$OUT/rollout.json" 2>>"$OUT/errors.txt" || note "rollout read failed"
fi

if [ -n "${KP_RUN_DIR:-}" ] && [ -n "${KP_MODE:-}" ]; then
  case "$PHASE" in
    pre)
      kp_kubepulse_images "$OUT/kubepulse-images.tsv" || note "KubePulse images failed"
      max_s=$((IMPACT_TIMEOUT_S + POST_IMPACT_OBSERVE_S + DETECT_WINDOW_S + 600))
      kpruntime_watch_start "$KP_MODE" "$max_s" --expect-modes cohort --expect-entity "$NODE" \
        --expect-features probe_large_payload_success || {
        note "runtime watcher did not start"
        rc=1
      }
      ;;
    post)
      [ -n "$MONITOR" ] || note "no RolloutMonitor name recorded by setup.sh"
      kpruntime check --run-dir "$KP_RUN_DIR" --scenario S4 --mode "$KP_MODE" --window-s "$DETECT_WINDOW_S" \
        --node "$NODE" --rollout-name "${MONITOR:-unknown}" --feature probe_large_payload_success \
        --rule-comment "$S4_RULE_COMMENT" \
        >"$OUT/ground-truth-check.out" 2>"$OUT/ground-truth-check.log" || {
        note "ground-truth check failed (see ground-truth-check.log)"
        rc=1
      }
      log "ground truth: $(tr -d '\r' <"$OUT/ground-truth-check.out" 2>/dev/null)"
      for n in $(kind_nodes); do
        s4_rules_dump kp_node_exec "$n" >"$OUT/s4-rules-$n.end.txt" 2>>"$OUT/errors.txt" || note "iptables dump on $n failed"
      done
      ;;
  esac
fi
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
exit "$rc"
