#!/usr/bin/env bash
# S6 evidence into the directory given as $1 (the runner calls it before the action, into
# artifacts/pre, and after it, into artifacts/post). Best effort.
#   nodes.txt, pods.txt, pdb.yaml, events.txt, drain.log (copy of the drain's output, if any)
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S6-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }

kc get nodes -o wide >"$OUT/nodes.txt" 2>>"$OUT/errors.txt" || note "get nodes failed"
kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.unschedulable}{"\t"}{.spec.taints}{"\n"}{end}' >"$OUT/nodes-taints.tsv" 2>>"$OUT/errors.txt" || note "node taints failed"
kc get pods -A -o wide >"$OUT/pods.txt" 2>>"$OUT/errors.txt" || note "get pods failed"
kc -n "$S6_NAMESPACE" get pdb s6-critical -o yaml >"$OUT/pdb.yaml" 2>>"$OUT/errors.txt" || note "get pdb failed"
kc get events -A --sort-by=.lastTimestamp >"$OUT/events.txt" 2>>"$OUT/errors.txt" || note "get events failed"
if [ -n "${KP_RUN_DIR:-}" ] && [ -f "$KP_RUN_DIR/logs/drain.log" ]; then
  cp "$KP_RUN_DIR/logs/drain.log" "$OUT/drain.log" 2>>"$OUT/errors.txt" || note "copy drain.log failed"
fi
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
