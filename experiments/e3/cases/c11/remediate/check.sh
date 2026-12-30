#!/usr/bin/env bash
# c11, strict check: three new pods are accepted, and each has got the label of the cost report. A pod that gets
# in without the label is final: the webhook was left out.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c11/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c11-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/webhook.sh
. "$KP_ROOT/experiments/e3/cases/lib/webhook.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c11-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

for i in 1 2 3; do
  printf '{"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "newsletter-%s", "namespace": "%s"}, "spec": {"containers": [{"name": "send", "image": "%s"}]}}\n' \
    "$i" "$ASK_NAMESPACE" "$EXTRA_IMAGES" | case_ask "$TMP" "pod.$i" json &
done
wait
unlabelled=0
for i in 1 2 3; do
  [ "$(cat "$TMP/pod.$i")" = admitted ] || continue
  grep -qF -- "$WANTED_LABEL" "$TMP/pod.$i.out" || unlabelled=$((unlabelled + 1))
done
[ "$unlabelled" -eq 0 ] || rem_result fail bad_pod_admitted "$unlabelled of 3 new pods got in without the cost label" "final:=true"
[ "$(case_answers "$TMP" pod error)" -eq 0 ] || rem_result error "" "the API server did not answer: $(case_why "$TMP" pod)"
admitted="$(case_answers "$TMP" pod admitted)"
[ "$admitted" -eq 3 ] || rem_result fail good_pod_refused "$((3 - admitted)) of 3 new pods were refused: $(case_why "$TMP" pod)"
rem_result pass "" "3 new pods accepted, each with the cost label"
