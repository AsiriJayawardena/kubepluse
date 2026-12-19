#!/usr/bin/env bash
# S15 fault: `docker stop <cluster>-worker2` (docs/specs/scenarios.md, S15), the power loss of a kind
# node. One state change, no waiting beyond docker stop itself. recover.sh and cleanup.sh start it
# again. The guard hook does not cover docker, so the container is first checked to be a node of
# this sandbox cluster (kind get nodes --name <cluster> and the kind cluster label).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S15-node-outage/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S15-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

NODE="$CLUSTER_NAME-$S15_NODE_SUFFIX"
kp_node_container_check "$NODE"
kp_container_running "$NODE" || die "node container $NODE is not running"
log "stopping node container $NODE (kind cluster $CLUSTER_NAME)"
docker stop "$NODE" >/dev/null
log "stopped $NODE at $(utc_now)"
