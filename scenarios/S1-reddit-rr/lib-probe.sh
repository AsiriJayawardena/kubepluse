# shellcheck shell=bash
# S1 cross-node probe, shared by verify.sh (kind, through kc) and testbed/vm/upgrade.sh
# (Tier 2, through t2_kc). Sourced, never run; it touches a cluster only through the
# kubectl function passed in, which pins the context and enforces the sandbox check.
#
# s1_probe KUBECTL_FN NAMESPACE SELECTOR WGET_TIMEOUT_S HARD_TIMEOUT_S TMP_DIR
#   Every Running probe pod wgets every probe pod on another node, through
#   `KUBECTL_FN exec` (API server -> kubelet, which works while the pod network is broken).
#   Sources run in parallel. Sets:
#     S1P_ERROR        non-empty when the probe itself failed (then the others are unset)
#     S1P_OK S1P_TOTAL measured successes and pairs
#     S1P_EXPECTED     pairs the running pods should give
#     S1P_EXEC_ERRORS  sources whose exec failed (their pairs are not counted)
#     S1P_PODS S1P_NODES
#     S1P_FAILED       JSON array body of failed pairs, "<source node>><target ip>"

# The in-pod probe (busybox sh): wget each target IP, print "<ip> ok|fail".
# shellcheck disable=SC2016 # expanded by the pod's shell, not here
S1_IN_POD_PROBE='w=$1; h=$2; shift 2
if command -v timeout >/dev/null 2>&1; then to="timeout $h"; else to=""; fi
for ip in "$@"; do
  if $to wget -q -T "$w" -O /dev/null "http://$ip:8080/index.html" >/dev/null 2>&1; then echo "$ip ok"; else echo "$ip fail"; fi
done'

s1_probe() {
  local kfn="$1" ns="$2" sel="$3" wt="$4" ht="$5" tmp="$6"
  local i j name node rc src ip res targets n
  S1P_ERROR=""
  S1P_OK=0
  S1P_TOTAL=0
  S1P_EXPECTED=0
  S1P_EXEC_ERRORS=0
  S1P_FAILED=""
  S1P_PODS=0
  S1P_NODES=0
  mkdir -p "$tmp"
  # Running, non-terminating probe pods: "<pod> <node> <ip>".
  if ! "$kfn" -n "$ns" get pods -l "$sel" \
    -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.podIP}{" "}{.status.phase}{" "}{.metadata.deletionTimestamp}{"\n"}{end}' \
    >"$tmp/pods.raw" 2>"$tmp/get.err"; then
    S1P_ERROR="kubectl get pods failed: $(tr -d '\r' <"$tmp/get.err" | head -n 1)"
    return 0
  fi
  tr -d '\r' <"$tmp/pods.raw" | awk 'NF == 4 && $4 == "Running" && $3 != "" {print $1, $2, $3}' >"$tmp/pods"
  # shellcheck disable=SC2034 # an output of this function, read by verify.sh
  S1P_PODS="$(wc -l <"$tmp/pods" | tr -d ' ')"
  S1P_NODES="$(awk '{print $2}' "$tmp/pods" | sort -u | wc -l | tr -d ' ')"
  if [ "$S1P_NODES" -lt 2 ]; then
    S1P_ERROR="need running probe pods on at least 2 nodes, found $S1P_NODES"
    return 0
  fi

  i=0
  while read -r name node _; do
    targets="$(awk -v n="$node" '$2 != n {print $3}' "$tmp/pods" | tr '\n' ' ')"
    n="$(printf '%s\n' "$targets" | wc -w | tr -d ' ')"
    [ "$n" -gt 0 ] || continue
    i=$((i + 1))
    S1P_EXPECTED=$((S1P_EXPECTED + n))
    printf '%s\n' "$node" >"$tmp/src.$i"
    (
      # shellcheck disable=SC2086 # one argument per target IP
      "$kfn" -n "$ns" exec "$name" -c httpd -- sh -c "$S1_IN_POD_PROBE" probe "$wt" "$ht" $targets \
        >"$tmp/out.$i" 2>"$tmp/err.$i"
      echo "$?" >"$tmp/rc.$i"
    ) &
  done <"$tmp/pods"
  wait

  j=1
  while [ "$j" -le "$i" ]; do
    rc="$(cat "$tmp/rc.$j" 2>/dev/null || echo 255)"
    if [ "$rc" != 0 ]; then
      S1P_EXEC_ERRORS=$((S1P_EXEC_ERRORS + 1))
    else
      src="$(cat "$tmp/src.$j")"
      tr -d '\r' <"$tmp/out.$j" >"$tmp/out.$j.clean"
      while read -r ip res; do
        case "$res" in
          ok)
            S1P_OK=$((S1P_OK + 1))
            S1P_TOTAL=$((S1P_TOTAL + 1))
            ;;
          fail)
            S1P_TOTAL=$((S1P_TOTAL + 1))
            S1P_FAILED="$S1P_FAILED${S1P_FAILED:+,}\"$src>$ip\""
            ;;
        esac
      done <"$tmp/out.$j.clean"
    fi
    j=$((j + 1))
  done
  if [ "$S1P_TOTAL" -eq 0 ]; then
    # shellcheck disable=SC2034 # an output of this function, read by verify.sh
    S1P_ERROR="no probe results (exec errors: $S1P_EXEC_ERRORS of $i)"
  fi
  return 0
}

# s1_ratio OK TOTAL: success ratio with 4 decimals.
s1_ratio() { awk -v o="$1" -v t="$2" 'BEGIN { if (t > 0) printf "%.4f", o / t; else printf "0" }'; }
