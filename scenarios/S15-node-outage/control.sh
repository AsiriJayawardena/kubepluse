#!/usr/bin/env bash
# S15 control: planned maintenance on the same worker (docs/specs/scenarios.md, S15): cordon, drain,
# wait, uncordon. Expected: change records for the cordon and the uncordon, and no node_down incident.
#
# --delete-emptydir-data: the bundled VictoriaMetrics pod on this worker has an emptyDir (/tmp), and
# `kubectl drain` refuses such pods without the flag. Planned maintenance drains them too.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
kc cordon "$NODE"
rc=0
kc drain "$NODE" --ignore-daemonsets --delete-emptydir-data --timeout="${S15_DRAIN_TIMEOUT_S}s" || rc=$?
log "maintenance window: waiting ${S15_MAINT_WAIT_S}s before uncordon"
sleep "$S15_MAINT_WAIT_S"
kc uncordon "$NODE"
[ "$rc" -eq 0 ] || die "drain of $NODE failed (exit $rc); the node was uncordoned again"
