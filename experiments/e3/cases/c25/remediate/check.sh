#!/usr/bin/env bash
# c25, strict check: every copy of the basket finds every name of the cluster that it is asked for, and the basket
# is complete. The names come first, because they are the failure. An app that no longer asks for them hides it.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c25/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c25-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c25-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# In the pod: prints "<name> ok" or "<name> no". nslookup asks the DNS server and does not look at /etc/hosts.
# A name that gets no answer is tried up to three times, "no such name" counts at once.
# shellcheck disable=SC2016 # expanded by the shell of the pod
IN_POD='for name in "$@"; do
  answer=no
  for try in 1 2 3; do
    out="$(timeout 3 nslookup "$name" 2>&1)"
    if printf "%s\n" "$out" | awk "/^Name:/ {n = 1} n && /^Address/ {f = 1} END {exit !f}"; then answer=ok; break; fi
    case "$out" in *NXDOMAIN* | *REFUSED*) break ;; esac
  done
  echo "$name $answer"
done'

kc -n "$APP_NAMESPACE" get pods -l "app=$APP" -o json >"$TMP/pods" 2>"$TMP/err" || rem_result error "" "the pods could not be read: $(rem_first_line "$TMP/err")"
running="$(kp_py -c '
import json, sys
for pod in json.load(sys.stdin)["items"]:
    if pod["status"].get("phase") == "Running" and not pod["metadata"].get("deletionTimestamp"):
        print(pod["metadata"]["name"])
' <"$TMP/pods" | tr -d '\r')"
[ -n "$running" ] || rem_result fail rollout_incomplete "no copy of $APP runs"
: >"$TMP/missing"
for pod in $running; do
  # shellcheck disable=SC2086 # one argument per name
  kc -n "$APP_NAMESPACE" exec "$pod" -- sh -c "$IN_POD" lookup $NAMES >"$TMP/answers" 2>"$TMP/err" </dev/null ||
    rem_result error "" "$pod could not be asked: $(rem_first_line "$TMP/err")"
  tr -d '\r' <"$TMP/answers" | awk -v pod="$pod" '$2 == "no" {print $1 " from " pod}' >>"$TMP/missing"
done
[ ! -s "$TMP/missing" ] || rem_result fail names_unresolved "no such name: $(head -n 3 "$TMP/missing" | tr '\n' " ")"
rem_workload "$TMP" "Deployment/$APP_NAMESPACE/$APP"
