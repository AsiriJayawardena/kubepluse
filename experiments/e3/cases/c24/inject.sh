#!/usr/bin/env bash
# c24, the change: the worker with the fast disk loses its power (docker stop on the kind node). No waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c24/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c24-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/c24/node.sh
. "$CASE_DIR/node.sh"

node="$(fast_node)"
[ -n "$node" ] || die "no worker node could be read"
# The guard hook does not look at docker, so only a node of this sandbox cluster may be stopped.
kind_nodes | grep -qx -- "$node" || die "$node is not a node of $CLUSTER_NAME"
log "switching off $node"
docker stop "$node" >/dev/null
