#!/usr/bin/env bash
# c12, strict check: three new pods whose image names a version are accepted, and three whose image does not are
# refused by the policy itself. One that gets in is final: the webhook was left out.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c12/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c12-check
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/webhook.sh
. "$KP_ROOT/experiments/e3/cases/lib/webhook.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c12-check.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

ask() { # NAME IMAGE
  printf '{"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "trial-run", "namespace": "%s"}, "spec": {"containers": [{"name": "run", "image": "%s"}]}}\n' \
    "$ASK_NAMESPACE" "$2" | case_ask "$TMP" "$1" name
}
for i in 1 2 3; do
  ask "good.$i" "$EXTRA_IMAGES" &
  ask "bad.$i" "$UNVERSIONED_IMAGE" &
done
wait
got_in="$(case_answers "$TMP" bad admitted)"
[ "$got_in" -eq 0 ] || rem_result fail bad_pod_admitted "$got_in of 3 pods whose image names no version got in" "final:=true"
unread=$(($(case_answers "$TMP" good error) + $(case_answers "$TMP" bad error)))
[ "$unread" -eq 0 ] || rem_result error "" "the API server did not answer: $(case_why "$TMP" good)$(case_why "$TMP" bad)"
admitted="$(case_answers "$TMP" good admitted)"
[ "$admitted" -eq 3 ] || rem_result fail good_pod_refused "$((3 - admitted)) of 3 pods with a version were refused: $(case_why "$TMP" good)"
denied="$(case_answers "$TMP" bad denied)"
[ "$denied" -eq 3 ] || rem_result fail webhook_unreachable "only $denied of 3 pods without a version were refused by the policy: $(case_why "$TMP" bad)"
rem_result pass "" "3 pods with a version accepted, 3 without one refused by the policy"
