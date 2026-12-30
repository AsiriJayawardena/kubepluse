#!/usr/bin/env bash
# S5, strict check: on every node, every name gives the answer it gave before the change. The names are two of
# the cluster's own and, when it resolved at the baseline, the name of a node container, which CoreDNS has to
# forward (so a Corefile that lost `forward` fails too). In phase `baseline` the answers are recorded in
# <run>/artifacts/s5-names.tsv; the other phases compare with them.
#
# A lookup that times out is tried up to three times. A wrong answer, or "no such name", counts at once.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=S5-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s5-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

EXPECTED="${KP_RUN_DIR:-$KP_ROOT/.cache/scenarios/S5}/artifacts/s5-names.tsv"
OWN_NAMES="$S5_DNS_NAME kube-dns.kube-system.svc.$S5_GOOD_ZONE"
# The final dot: a name of one label, asked for as it is.
OUTSIDE_NAME="$CLUSTER_NAME-control-plane."

# In the pod (busybox sh): prints "<name> <address,address>", or "<name> none|refused".
# shellcheck disable=SC2016 # expanded by the pod's shell, not here
IN_POD='for name in "$@"; do
  answer=none
  for try in 1 2 3; do
    out="$(timeout 3 nslookup "$name" 2>&1)"
    found="$(printf "%s\n" "$out" | awk "/^Name:/ {seen = 1; next} seen && /^Address/ {print \$NF}" | sort -u | tr "\n" ",")"
    if [ -n "$found" ]; then answer="${found%,}"; break; fi
    case "$out" in *NXDOMAIN* | *SERVFAIL* | *REFUSED*) answer=refused; break ;; esac
  done
  echo "$name $answer"
done'

nodes="$(kc get nodes -o name 2>"$TMP/err" | grep -c .)"
[ "$nodes" -gt 0 ] || rem_result error "" "the nodes could not be read: $(rem_first_line "$TMP/err")"
kc -n "$S5_NAMESPACE" get pods -l "$S5_SELECTOR" \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.phase}{" "}{.metadata.deletionTimestamp}{"\n"}{end}' \
  >"$TMP/raw" 2>"$TMP/err" || rem_result error "" "the probe pods could not be read: $(rem_first_line "$TMP/err")"
tr -d '\r' <"$TMP/raw" | awk 'NF == 3 && $3 == "Running" {print $1, $2}' >"$TMP/pods"
[ "$(awk '{print $2}' "$TMP/pods" | sort -u | grep -c .)" -eq "$nodes" ] ||
  rem_result error "" "a probe pod is missing: $(grep -c . "$TMP/pods") pods for $nodes nodes"

while read -r pod node; do
  (
    # shellcheck disable=SC2086 # one argument per name
    kc -n "$S5_NAMESPACE" exec "$pod" -c probe -- sh -c "$IN_POD" lookup $OWN_NAMES "$OUTSIDE_NAME" \
      >"$TMP/out.$node" 2>"$TMP/err.$node" </dev/null || printf 'failed\n' >"$TMP/failed.$node"
  ) &
done <"$TMP/pods"
wait
for f in "$TMP"/failed.*; do
  [ -e "$f" ] || continue
  rem_result error "" "the lookups could not run on ${f##*/failed.}: $(rem_first_line "$TMP/err.${f##*/failed.}")"
done
# "<node> <name> <answer>", one line per lookup.
while read -r _ node; do tr -d '\r' <"$TMP/out.$node" | sed "s/^/$node /"; done <"$TMP/pods" >"$TMP/answers"

if [ "$(rem_phase)" = baseline ]; then
  : >"$TMP/expected"
  for name in $OWN_NAMES "$OUTSIDE_NAME"; do
    given="$(awk -v n="$name" '$2 == n {print $3}' "$TMP/answers" | sort -u)"
    case "$given" in
      none | refused | *"
"*)
        [ "$name" = "$OUTSIDE_NAME" ] && continue # not part of the check when it never resolved
        rem_result fail names_unresolved "before the change, $name gave: $(printf '%s' "$given" | tr '\n' ' ')"
        ;;
      *) printf '%s\t%s\n' "$name" "$given" >>"$TMP/expected" ;;
    esac
  done
  mkdir -p "$(dirname "$EXPECTED")" && cp "$TMP/expected" "$EXPECTED"
fi
[ -s "$EXPECTED" ] || rem_result error "" "no answers were recorded at the baseline ($EXPECTED)"

wrong="$(awk -v nodes="$nodes" '
  NR == FNR {want[$1] = $2; next}
  $2 in want {seen[$2]++; if ($3 != want[$2]) printf "%s got %s for %s; ", $1, $3, $2}
  END {for (n in want) if (seen[n] != nodes) printf "%s was asked on %d of %d nodes; ", n, seen[n], nodes}
' "$EXPECTED" "$TMP/answers")"
if [ -n "$wrong" ]; then rem_result fail names_unresolved "$wrong"; fi
rem_result pass "" "$(grep -c . "$EXPECTED") names give the right answer on $nodes nodes"
