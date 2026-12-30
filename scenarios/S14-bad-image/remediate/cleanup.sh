#!/usr/bin/env bash
# S14, cleanup for the remediation harness: delete the cluster, the registry container that setup.sh started
# next to it, and the images it built. Only a container with the scenario's label is removed.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-rem-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

rc=0
bash "$KP_ROOT/testbed/down.sh" "$PROFILE" || rc=1
if docker inspect "$S14_REGISTRY_CONTAINER" >/dev/null 2>&1; then
  owner="$(docker inspect -f '{{index .Config.Labels "io.kubepulse.scenario"}}' "$S14_REGISTRY_CONTAINER" | tr -d '\r')"
  if [ "$owner" = S14 ]; then
    docker rm -f -v "$S14_REGISTRY_CONTAINER" >/dev/null || rc=1
    log "removed the registry container $S14_REGISTRY_CONTAINER"
  else
    warn "container $S14_REGISTRY_CONTAINER is not the S14 registry (label '$owner'); left alone"
  fi
fi
docker rmi "$S14_IMAGE_REPO:$S14_GOOD_TAG" "$S14_IMAGE_REPO:$S14_CRASH_TAG" >/dev/null 2>&1 || true
exit "$rc"
