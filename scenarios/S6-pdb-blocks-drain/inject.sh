#!/usr/bin/env bash
# S6 fault: drain the worker that runs s6-critical. The PDB allows 0 disruptions, so the
# eviction is refused and the drain keeps retrying. The drain runs in the background (it
# lasts DRAIN_TIMEOUT_S); this script returns at once. Its output goes to logs/drain.log
# of the run directory.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S6-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

node="$(kc get nodes -l "$S6_PIN_LABEL=true" -o jsonpath='{.items[0].metadata.name}' | tr -d '\r')"
[ -n "$node" ] || die "no node carries $S6_PIN_LABEL"
logdir="${KP_RUN_DIR:-$KP_ROOT/.cache/s6}/logs"
mkdir -p "$logdir"
kc drain "$node" --ignore-daemonsets --timeout="${DRAIN_TIMEOUT_S}s" >"$logdir/drain.log" 2>&1 </dev/null &
log "drain of $node started in the background (pid $!, log $logdir/drain.log)"
