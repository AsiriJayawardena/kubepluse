#!/usr/bin/env bash
# S6 control: the same drain, on the worker that has no PDB-protected pod, then uncordon.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S6-pdb-blocks-drain/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S6-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

node="$(kc get nodes -l "$S6_FREE_LABEL=true" -o jsonpath='{.items[0].metadata.name}' | tr -d '\r')"
[ -n "$node" ] || die "no node carries $S6_FREE_LABEL"
logdir="${KP_RUN_DIR:-$KP_ROOT/.cache/s6}/logs"
mkdir -p "$logdir"
kc drain "$node" --ignore-daemonsets --timeout="${DRAIN_TIMEOUT_S}s" >"$logdir/drain.log" 2>&1 </dev/null
kc uncordon "$node"
