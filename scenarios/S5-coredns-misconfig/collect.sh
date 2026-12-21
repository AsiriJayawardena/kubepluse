#!/usr/bin/env bash
# S5 evidence into the directory given as $1. The runner calls it before the action (artifacts/pre)
# and after the impact window (artifacts/post, with the fault still in place).
#   pre:  the Corefile, CoreDNS and probe pods, the agents' DNS probe metrics, core metrics; then
#         starts the runtime watcher (scenarios/lib/kpruntime.py watch)
#   post: the same evidence; then the ground-truth check (kpruntime.py check --scenario S5), which
#         waits for the end of the detection window, stops the watcher and writes
#         <run>/ground-truth.json
# Standalone (no runner) only the evidence is collected.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
PHASE="$(basename "$OUT")"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }
rc=0 # 1 when the watcher or the ground-truth check could not run (a run error for the runner)

s5_current_corefile kc "$OUT/Corefile" 2>>"$OUT/errors.txt" || note "get coredns ConfigMap failed"
kc -n "$S5_COREDNS_NAMESPACE" get deployment,pods -l k8s-app=kube-dns -o wide >"$OUT/coredns.txt" 2>>"$OUT/errors.txt" || note "get coredns failed"
kc -n "$S5_NAMESPACE" get pods -o wide >"$OUT/s5-pods.txt" 2>>"$OUT/errors.txt" || note "get s5 pods failed"
kc -n "$S5_COREDNS_NAMESPACE" get events --sort-by=.lastTimestamp >"$OUT/kube-system-events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
for n in $(kind_nodes); do
  kp_node_exec "$n" curl -s --max-time 5 "http://127.0.0.1:9469/metrics" 2>/dev/null |
    grep -E '^kubepulse_probe_(success_ratio|failures_total)' >"$OUT/agent-probes-$n.txt" || note "agent metrics on $n failed"
done
kpcore metrics >"$OUT/core-metrics.json" 2>>"$OUT/errors.txt" || note "core metrics failed"

if [ -n "${KP_RUN_DIR:-}" ] && [ -n "${KP_MODE:-}" ]; then
  case "$PHASE" in
    pre)
      kp_kubepulse_images "$OUT/kubepulse-images.tsv" || note "KubePulse images failed"
      max_s=$((IMPACT_TIMEOUT_S + POST_IMPACT_OBSERVE_S + DETECT_WINDOW_S + 600))
      kpruntime_watch_start "$KP_MODE" "$max_s" --expect-features probe_dns_success || {
        note "runtime watcher did not start"
        rc=1
      }
      ;;
    post)
      kpruntime check --run-dir "$KP_RUN_DIR" --scenario S5 --mode "$KP_MODE" --window-s "$DETECT_WINDOW_S" \
        --bad-zone "$S5_BAD_ZONE" \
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
