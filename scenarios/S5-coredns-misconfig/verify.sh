#!/usr/bin/env bash
# S5 verify: do in-pod DNS lookups of the cluster's own names work? (docs/specs/scenarios.md, S5)
#
# Every running s5-probe pod looks up $S5_DNS_NAME $S5_LOOKUPS times with busybox nslookup through
# its cluster resolver, via `kubectl exec` (API server -> kubelet, which does not use cluster DNS).
# A lookup succeeds when nslookup prints an answer (a `Name:` line).
#
# Prints one JSON line {"ts","metric","value","state",...}; value is the success ratio over every
# pod and lookup. Exit codes: 0 healthy (>= HEALTHY_MIN), 10 impacted (< IMPACTED_BELOW),
# 11 degraded, 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=dns_success_ratio
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s5-verify.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
fail() {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}

# The in-pod probe (busybox sh): prints "<ok> <total>".
# shellcheck disable=SC2016 # expanded by the pod's shell, not here
IN_POD='name=$1; n=$2; t=$3; ok=0; i=0
while [ "$i" -lt "$n" ]; do
  i=$((i + 1))
  if timeout "$t" nslookup "$name" 2>/dev/null | grep -q "^Name:"; then ok=$((ok + 1)); fi
done
echo "$ok $n"'

kc -n "$S5_NAMESPACE" get pods -l "$S5_SELECTOR" \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.phase}{" "}{.metadata.deletionTimestamp}{"\n"}{end}' \
  >"$TMP/pods.raw" 2>"$TMP/get.err" || fail "kubectl get pods failed: $(tr -d '\r' <"$TMP/get.err" | head -n 1)"
tr -d '\r' <"$TMP/pods.raw" | awk 'NF == 3 && $3 == "Running" {print $1, $2}' >"$TMP/pods"
[ -s "$TMP/pods" ] || fail "no running s5-probe pods"

i=0
while read -r name node; do
  i=$((i + 1))
  printf '%s\n' "$node" >"$TMP/node.$i"
  (
    kc -n "$S5_NAMESPACE" exec "$name" -c probe -- sh -c "$IN_POD" probe "$S5_DNS_NAME" "$S5_LOOKUPS" "$S5_LOOKUP_TIMEOUT_S" \
      >"$TMP/out.$i" 2>"$TMP/err.$i"
    echo "$?" >"$TMP/rc.$i"
  ) &
done <"$TMP/pods"
wait

ok=0
total=0
errors=0
per_node=""
j=1
while [ "$j" -le "$i" ]; do
  line="$(tr -d '\r' <"$TMP/out.$j" 2>/dev/null | awk 'NF == 2 {print; exit}')"
  if [ "$(cat "$TMP/rc.$j" 2>/dev/null || echo 255)" = 0 ] && [ -n "$line" ]; then
    # shellcheck disable=SC2086 # split "<ok> <total>" into $1 and $2
    set -- $line
    ok=$((ok + $1))
    total=$((total + $2))
    per_node="$per_node${per_node:+,}\"$(cat "$TMP/node.$j")\":\"$1/$2\""
  else
    errors=$((errors + 1))
  fi
  j=$((j + 1))
done
[ "$total" -gt 0 ] || fail "no lookup results (exec errors: $errors of $i)"
value="$(awk -v o="$ok" -v t="$total" 'BEGIN { printf "%.4f", o / t }')"
state="$(ratio_state "$value" "$HEALTHY_MIN" "$IMPACTED_BELOW")"
kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=$value" "state=$state" "ok:=$ok" "total:=$total" \
  "exec_errors:=$errors" "name=$S5_DNS_NAME" "per_node:={$per_node}"
case "$state" in
  healthy) exit 0 ;;
  impacted) exit 10 ;;
  *) exit 11 ;;
esac
