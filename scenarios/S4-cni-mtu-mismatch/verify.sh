#!/usr/bin/env bash
# S4 verify: do large transfers into the upgraded node's pods still work? (docs/specs/scenarios.md, S4)
#
# Every running s4-probe pod fetches /small (3 bytes) and /large (64 KiB, the full body is checked)
# from the s4-probe pod on every other node, through `kubectl exec` (API server -> kubelet, which
# the fault does not touch). The metric is the large-fetch success ratio of the pairs whose client
# runs on the upgraded node (its inbound path is the one with the small MTU); small fetches over all
# pairs show that the pod network itself still works.
#
# Prints one JSON line {"ts","metric","value","state",...}; value is that large-fetch ratio.
# Exit codes: 0 healthy (large over every pair >= HEALTHY_MIN and small >= SMALL_HEALTHY_MIN),
# 10 impacted (large into the node < IMPACTED_BELOW while small >= SMALL_HEALTHY_MIN),
# 11 degraded (anything else), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=large_payload_success_into_upgraded_node
NODE="$CLUSTER_NAME-$S4_NODE_SUFFIX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s4-verify.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
fail() {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}

# The in-pod probe (busybox sh): "<ip> <small ok|fail> <large ok|fail>" per target.
# shellcheck disable=SC2016 # expanded by the pod's shell, not here
IN_POD='w=$1; h=$2; shift 2
for ip in "$@"; do
  s=fail; l=fail
  if timeout "$h" wget -q -T "$w" -O /dev/null "http://$ip:8080/small" >/dev/null 2>&1; then s=ok; fi
  n=$(timeout "$h" wget -q -T "$w" -O - "http://$ip:8080/large" 2>/dev/null | wc -c)
  if [ "$((n))" -eq 65536 ]; then l=ok; fi
  echo "$ip $s $l"
done'

kc -n "$S4_NAMESPACE" get pods -l "$S4_PROBE_SELECTOR" \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.podIP}{" "}{.status.phase}{" "}{.metadata.deletionTimestamp}{"\n"}{end}' \
  >"$TMP/pods.raw" 2>"$TMP/get.err" || fail "kubectl get pods failed: $(tr -d '\r' <"$TMP/get.err" | head -n 1)"
tr -d '\r' <"$TMP/pods.raw" | awk 'NF == 4 && $4 == "Running" && $3 != "" {print $1, $2, $3}' >"$TMP/pods"
[ "$(awk '{print $2}' "$TMP/pods" | sort -u | grep -c .)" -ge 2 ] || fail "need running s4-probe pods on at least 2 nodes"
grep -q " $NODE " "$TMP/pods" || fail "no running s4-probe pod on $NODE"

i=0
while read -r name node _; do
  targets="$(awk -v n="$node" '$2 != n {print $3}' "$TMP/pods" | tr '\n' ' ')"
  [ -n "$targets" ] || continue
  i=$((i + 1))
  printf '%s\n' "$node" >"$TMP/src.$i"
  (
    # shellcheck disable=SC2086 # one argument per target IP
    kc -n "$S4_NAMESPACE" exec "$name" -c httpd -- sh -c "$IN_POD" probe "$S4_WGET_TIMEOUT_S" $((S4_WGET_TIMEOUT_S + 3)) $targets \
      >"$TMP/out.$i" 2>"$TMP/err.$i"
    echo "$?" >"$TMP/rc.$i"
  ) &
done <"$TMP/pods"
wait

: >"$TMP/results"
errors=0
j=1
while [ "$j" -le "$i" ]; do
  if [ "$(cat "$TMP/rc.$j" 2>/dev/null || echo 255)" = 0 ]; then
    src="$(cat "$TMP/src.$j")"
    tr -d '\r' <"$TMP/out.$j" | awk -v s="$src" 'NF == 3 {print s, $1, $2, $3}' >>"$TMP/results"
  else
    errors=$((errors + 1))
  fi
  j=$((j + 1))
done
[ -s "$TMP/results" ] || fail "no probe results (exec errors: $errors of $i)"

kp_py -c '
import datetime, json, sys
metric, node, healthy, impacted, small_min, errors = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5]), int(sys.argv[6])
rows = [l.split() for l in open(sys.argv[7], encoding="utf-8") if len(l.split()) == 4]
def ratio(sel, col):
    xs = [r for r in rows if sel(r)]
    return (round(sum(1 for r in xs if r[col] == "ok") / len(xs), 4) if xs else None), len(xs)
into, n_into = ratio(lambda r: r[0] == node, 3)
large_all, n_all = ratio(lambda r: True, 3)
small_all, _ = ratio(lambda r: True, 2)
out_of, _ = ratio(lambda r: r[0] != node, 3)
now = datetime.datetime.now(datetime.timezone.utc)
line = {"ts": now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000), "metric": metric, "value": into,
        "node": node, "pairs_into_node": n_into, "large_into_node": into, "large_from_other_clients": out_of,
        "large_all": large_all, "small_all": small_all, "pairs": n_all, "exec_errors": errors,
        "failed": sorted("%s>%s:%s" % (r[0], r[1], "small" if r[2] != "ok" else "large") for r in rows if r[2] != "ok" or r[3] != "ok")[:20]}
if into is None or small_all is None:
    line["state"] = "error"; line["error"] = "no pairs with a client on the upgraded node"; print(json.dumps(line)); sys.exit(2)
if into < impacted and small_all >= small_min:
    line["state"] = "impacted"; code = 10
elif large_all >= healthy and small_all >= small_min and errors == 0:
    line["state"] = "healthy"; code = 0
else:
    line["state"] = "degraded"; code = 11
print(json.dumps(line, separators=(",", ":")))
sys.exit(code)
' "$METRIC" "$NODE" "$HEALTHY_MIN" "$IMPACTED_BELOW" "$SMALL_HEALTHY_MIN" "$errors" "$(kp_native_path "$TMP/results")"
