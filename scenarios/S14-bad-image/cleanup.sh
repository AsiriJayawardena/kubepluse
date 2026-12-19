#!/usr/bin/env bash
# S14 cleanup: stop the incident watcher, delete the scenario's namespaces, the registry container
# and the s14-web images it put on the nodes and the host, and record the time so the next S14 run
# on this cluster waits until this run's incident is resolved and past its re-open window.
# The cluster itself is deleted only when this run created it (reported runs on fresh clusters);
# a reused cluster such as kubepulse-default, which carries the KubePulse install, is kept.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-cleanup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

kpcore_watch_stop || true
if kp_cluster_created_by_run; then
  log "this run created $CLUSTER_NAME: deleting it"
  bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
  exit $?
fi

rc=0
kc delete namespace "$S14_NAMESPACE" --ignore-not-found --wait=true --timeout=180s || rc=1
kc delete namespace "$S14_REGISTRY_NAMESPACE" --ignore-not-found --wait=true --timeout=120s || rc=1
if docker inspect "$S14_REGISTRY_CONTAINER" >/dev/null 2>&1; then
  owner="$(docker inspect -f '{{index .Config.Labels "io.kubepulse.scenario"}}' "$S14_REGISTRY_CONTAINER" | tr -d '\r')"
  if [ "$owner" = S14 ]; then
    docker rm -f -v "$S14_REGISTRY_CONTAINER" >/dev/null || rc=1
    log "removed registry container $S14_REGISTRY_CONTAINER"
  else
    warn "container $S14_REGISTRY_CONTAINER is not the S14 registry (label '$owner'); left alone"
  fi
fi
for n in $(kind_nodes); do
  docker exec "$n" crictl rmi "$S14_IMAGE_REPO:$S14_GOOD_TAG" "$S14_IMAGE_REPO:$S14_CRASH_TAG" >/dev/null 2>&1 || true
done
docker rmi "$S14_IMAGE_REPO:$S14_GOOD_TAG" "$S14_IMAGE_REPO:$S14_CRASH_TAG" >/dev/null 2>&1 || true
# The next S14 run must wait only when this one may have left an incident on the entity: every
# fault run, and a control run whose ground truth did not pass (an unexpected incident).
gt_status="$(kp_py "$KP_JSON_PY" get "$(kp_native_path "$(kp_run_dir)/ground-truth.json")" status "" 2>/dev/null | tr -d '\r')" || gt_status=""
if [ "${KP_MODE:-fault}" != control ] || [ "$gt_status" != pass ]; then
  mkdir -p "$(kp_scn_cache_dir)"
  date +%s >"$(kp_scn_cache_dir)/S14.last-cleanup"
  log "recorded the cleanup time: the next S14 run on $CLUSTER_NAME waits until this run's incident is resolved and past its re-open window"
fi
log "S14 removed from $KCTX (cluster kept: not created by this run)"
exit "$rc"
