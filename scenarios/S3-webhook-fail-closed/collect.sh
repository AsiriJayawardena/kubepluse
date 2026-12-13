#!/usr/bin/env bash
# S3 evidence into the directory given as $1 (the runner calls it before the action, into
# artifacts/pre, and after it, into artifacts/post). Best effort. Never reads Secrets.
#   webhook-config.yaml (caBundle removed), deploy.yaml, pods.txt, service.yaml, nodes.txt, events.txt
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S3-webhook-fail-closed/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S3-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }

kc get validatingwebhookconfiguration "$S3_WEBHOOK_NAME" -o yaml 2>>"$OUT/errors.txt" | grep -v 'caBundle:' >"$OUT/webhook-config.yaml" || note "get webhook config failed"
kc -n "$S3_WEBHOOK_NS" get deploy s3-webhook -o yaml >"$OUT/deploy.yaml" 2>>"$OUT/errors.txt" || note "get deploy failed"
kc -n "$S3_WEBHOOK_NS" get svc s3-webhook -o yaml >"$OUT/service.yaml" 2>>"$OUT/errors.txt" || note "get svc failed"
kc -n "$S3_WEBHOOK_NS" get pods -o wide >"$OUT/pods.txt" 2>>"$OUT/errors.txt" || note "get pods failed"
kc get nodes -o wide >"$OUT/nodes.txt" 2>>"$OUT/errors.txt" || note "get nodes failed"
kc get events -A --sort-by=.lastTimestamp >"$OUT/events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
