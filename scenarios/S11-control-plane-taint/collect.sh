#!/usr/bin/env bash
# S11 evidence into the directory given as $1 (the runner calls it before the action, into
# artifacts/pre, and after it, into artifacts/post). Best effort.
#   node-taints.tsv, nodes.txt, ds.yaml, pods.txt, events.txt
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S11-control-plane-taint/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S11-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }

kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.labels}{"\t"}{.spec.taints}{"\n"}{end}' >"$OUT/node-taints.tsv" 2>>"$OUT/errors.txt" || note "node taints failed"
kc get nodes -o wide >"$OUT/nodes.txt" 2>>"$OUT/errors.txt" || note "get nodes failed"
kc -n "$S11_NAMESPACE" get ds s11-agent -o yaml >"$OUT/ds.yaml" 2>>"$OUT/errors.txt" || note "get ds failed"
kc -n "$S11_NAMESPACE" get pods -o wide >"$OUT/pods.txt" 2>>"$OUT/errors.txt" || note "get pods failed"
kc -n "$S11_NAMESPACE" get events --sort-by=.lastTimestamp >"$OUT/events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
