#!/usr/bin/env bash
# c26, setup: a cluster, the company's registry beside it with the app's image, and the signage apps.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c26/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c26-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/lib/case.sh
. "$KP_ROOT/experiments/e3/cases/lib/case.sh"
# shellcheck source=experiments/e3/cases/c26/registry.sh
. "$CASE_DIR/registry.sh"

bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
registry_up || die "the registry could not be started with the app's image"
sed "s|192\.0\.2\.10|$REGISTRY_IP|g" "$CASE_DIR/manifests/10-registry.yaml" | kc apply -f -
nodes_reach_it() {
  local node
  for node in $(kind_nodes); do
    docker exec "$node" curl -fsS --max-time 5 "http://localhost:$REGISTRY_NODE_PORT/v2/" >/dev/null 2>&1 || return 1
  done
}
wait_until 60 3 nodes_reach_it || die "a node does not reach the registry at localhost:$REGISTRY_NODE_PORT"
kc apply -f "$(kp_native_path "$CASE_DIR/manifests/20-signage.yaml")"
kc -n "$APP_NAMESPACE" rollout status "deployment/$APP" --timeout="${SETUP_TIMEOUT_S}s"
kc -n "$APP_NAMESPACE" rollout status deployment/price-tags --timeout="${SETUP_TIMEOUT_S}s"
wait_until "$SETUP_TIMEOUT_S" 5 case_check_passes "$CASE_DIR" || die "the app is not healthy after ${SETUP_TIMEOUT_S}s"
log "ready on $KCTX, with the registry $REGISTRY_NAME at $REGISTRY_IP"
