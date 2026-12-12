#!/usr/bin/env bash
# S1 verify: cross-node pod-to-pod HTTP success ratio (docs/specs/scenarios.md, S1).
#
# Vantage point: every probe pod wgets every probe pod on another node, run through
# `kubectl exec` (API server -> kubelet over the node network), which keeps working while
# the fault breaks the pod network. Sources run in parallel; each request is bounded by
# PROBE_WGET_TIMEOUT_S (wget -T) and PROBE_HARD_TIMEOUT_S (busybox timeout).
#
# Prints one JSON line {"ts","metric","value","state",...}. Exit codes: 0 healthy
# (>= HEALTHY_MIN), 10 impacted (< IMPACTED_BELOW), 11 degraded, 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=cross_node_http_success_ratio
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kp-s1-verify.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

probe_error() { # message
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}

# Running, non-terminating probe pods: "<pod> <node> <ip>".
if ! kc -n "$PROBE_NAMESPACE" get pods -l "$PROBE_SELECTOR" \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.podIP}{" "}{.status.phase}{" "}{.metadata.deletionTimestamp}{"\n"}{end}' \
  >"$TMP_DIR/pods.raw" 2>"$TMP_DIR/get.err"; then
  probe_error "kubectl get pods failed: $(tr -d '\r' <"$TMP_DIR/get.err" | head -n 1)"
fi
tr -d '\r' <"$TMP_DIR/pods.raw" | awk 'NF == 4 && $4 == "Running" && $3 != "" {print $1, $2, $3}' >"$TMP_DIR/pods"
pods_running="$(wc -l <"$TMP_DIR/pods" | tr -d ' ')"
node_count="$(awk '{print $2}' "$TMP_DIR/pods" | sort -u | wc -l | tr -d ' ')"
[ "$node_count" -ge 2 ] || probe_error "need running probe pods on at least 2 nodes, found $node_count"

# The in-pod probe: wget each target IP, print "<ip> ok|fail".
# shellcheck disable=SC2016 # expanded by the pod's shell, not here
IN_POD='w=$1; h=$2; shift 2
if command -v timeout >/dev/null 2>&1; then to="timeout $h"; else to=""; fi
for ip in "$@"; do
  if $to wget -q -T "$w" -O /dev/null "http://$ip:8080/index.html" >/dev/null 2>&1; then echo "$ip ok"; else echo "$ip fail"; fi
done'

i=0
pairs_expected=0
while read -r name node _ip; do
  targets="$(awk -v n="$node" '$2 != n {print $3}' "$TMP_DIR/pods" | tr '\n' ' ')"
  [ -n "${targets// /}" ] || continue
  i=$((i + 1))
  pairs_expected=$((pairs_expected + $(printf '%s\n' $targets | grep -c .)))
  printf '%s\n' "$node" >"$TMP_DIR/src.$i"
  (
    # shellcheck disable=SC2086 # one argument per target IP
    kc -n "$PROBE_NAMESPACE" exec "$name" -c httpd -- sh -c "$IN_POD" probe \
      "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" $targets >"$TMP_DIR/out.$i" 2>"$TMP_DIR/err.$i"
    echo "$?" >"$TMP_DIR/rc.$i"
  ) &
done <"$TMP_DIR/pods"
wait

ok=0
total=0
exec_errors=0
failed=""
j=1
while [ "$j" -le "$i" ]; do
  rc="$(cat "$TMP_DIR/rc.$j" 2>/dev/null || echo 255)"
  if [ "$rc" != 0 ]; then
    exec_errors=$((exec_errors + 1))
  else
    src="$(cat "$TMP_DIR/src.$j")"
    tr -d '\r' <"$TMP_DIR/out.$j" >"$TMP_DIR/out.$j.clean"
    while read -r ip res; do
      case "$res" in
        ok)
          ok=$((ok + 1))
          total=$((total + 1))
          ;;
        fail)
          total=$((total + 1))
          failed="$failed${failed:+,}\"$src>$ip\""
          ;;
      esac
    done <"$TMP_DIR/out.$j.clean"
  fi
  j=$((j + 1))
done

[ "$total" -gt 0 ] || probe_error "no probe results (exec errors: $exec_errors of $i)"

ratio="$(awk -v o="$ok" -v t="$total" 'BEGIN { printf "%.4f", o / t }')"
state="$(ratio_state "$ratio" "$HEALTHY_MIN" "$IMPACTED_BELOW")"
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$ratio" "state=$state" \
  "ok:=$ok" "total:=$total" "pairs_expected:=$pairs_expected" "exec_errors:=$exec_errors" \
  "pods_running:=$pods_running" "nodes:=$node_count" "failed_pairs:=[$failed]"
case "$state" in
  healthy) exit 0 ;;
  impacted) exit 10 ;;
  *) exit 11 ;;
esac
