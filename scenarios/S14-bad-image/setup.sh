#!/usr/bin/env bash
# S14 setup (docs/specs/scenarios.md, S14): testbed, KubePulse ready, a local registry with
# s14-web:v1 (healthy) and s14-web:v3 (crashes at start) and never v2, then Deployment s14-web
# (3 replicas, v1, readiness probe, default rolling update) and its Service. Idempotent.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
require_cmd docker
require_cmd curl
case "$S14_VARIANT" in A | B) ;; *) die "S14_VARIANT must be A or B, got '$S14_VARIANT'" ;; esac
RUN_DIR="$(kp_run_dir)"
mkdir -p "$RUN_DIR/artifacts"

# ------------------------------------------------------------------ testbed and KubePulse
created=false
kind_cluster_exists || created=true
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
if [ "$created" = true ]; then kp_mark_cluster_created; fi
kp_ensure_kubepulse "$created"
kpcore_token_note

# ------------------------------------------------------------------ gap since the previous S14 run
resolve_min="$(kp_incident_setting resolveAfterMinutes 10)"
gap=$((2 * resolve_min * 60 + 60))
marker="$(kp_scn_cache_dir)/S14.last-cleanup"
waited=0
if [ -f "$marker" ]; then
  last="$(tr -d '\r\n' <"$marker")"
  case "$last" in '' | *[!0-9]*) last=0 ;; esac
  left=$((last + gap - $(date +%s)))
  if [ "$left" -gt 0 ]; then
    [ "$left" -le "$S14_GAP_WAIT_MAX_S" ] || die "the previous S14 run on $CLUSTER_NAME ended less than $gap s ago; its incident could absorb or re-open this one. Wait ${left}s (or raise S14_GAP_WAIT_MAX_S)"
    log "the previous S14 run on $CLUSTER_NAME ended $((gap - left)) s ago; waiting ${left}s so its incident (resolveAfterMinutes=$resolve_min) is resolved and past its re-open window"
    sleep "$left"
    waited="$left"
  fi
fi
for t in image_pull crash_loop; do
  n="$(kp_open_incidents "$t")"
  case "$n" in '' | 0 | 0.0) ;; *) warn "core reports $n open $t incident(s) before the run (another entity, or a leftover); the metrics-only checks count by type" ;; esac
done

# ------------------------------------------------------------------ registry container
if docker inspect "$S14_REGISTRY_CONTAINER" >/dev/null 2>&1; then
  owner="$(docker inspect -f '{{index .Config.Labels "io.kubepulse.scenario"}}' "$S14_REGISTRY_CONTAINER" | tr -d '\r')"
  [ "$owner" = S14 ] || die "container $S14_REGISTRY_CONTAINER exists but is not the S14 registry (label io.kubepulse.scenario='$owner')"
  kp_container_running "$S14_REGISTRY_CONTAINER" || docker start "$S14_REGISTRY_CONTAINER" >/dev/null
  log "reusing registry container $S14_REGISTRY_CONTAINER"
else
  log "starting registry container $S14_REGISTRY_CONTAINER ($REGISTRY_IMAGE) on the kind network, published on 127.0.0.1:$S14_REGISTRY_PORT"
  docker run -d --restart=no --name "$S14_REGISTRY_CONTAINER" --label io.kubepulse.scenario=S14 \
    --network kind -p "127.0.0.1:$S14_REGISTRY_PORT:5000" "$REGISTRY_IMAGE" >/dev/null
fi
registry_ok() { curl -fsS --max-time 5 "http://127.0.0.1:$S14_REGISTRY_PORT/v2/" >/dev/null 2>&1; }
wait_until 60 2 registry_ok || die "the registry does not answer on 127.0.0.1:$S14_REGISTRY_PORT"
registry_ip="$(docker inspect -f '{{with index .NetworkSettings.Networks "kind"}}{{.IPAddress}}{{end}}' "$S14_REGISTRY_CONTAINER" | tr -d '\r')"
case "$registry_ip" in
  [0-9]*.[0-9]*.[0-9]*.[0-9]*) ;;
  *) die "cannot read the registry's address on the kind network (got '$registry_ip')" ;;
esac

# ------------------------------------------------------------------ images v1 and v3 (never v2)
context="$(kp_native_path "$SCENARIO_DIR/image")"
for pair in "v1:$S14_GOOD_TAG" "v3:$S14_CRASH_TAG"; do
  target="${pair%%:*}"
  tag="${pair#*:}"
  log "building $S14_IMAGE_REPO:$tag (target $target, base $PROBE_IMAGE)"
  docker build -q --target "$target" --build-arg "BASE_IMAGE=$PROBE_IMAGE" -t "$S14_IMAGE_REPO:$tag" "$context" >/dev/null
  docker push -q "$S14_IMAGE_REPO:$tag" >/dev/null
done
tags="$(curl -fsS --max-time 10 "http://127.0.0.1:$S14_REGISTRY_PORT/v2/s14-web/tags/list" | tr -d '\r')" ||
  die "cannot list the registry's s14-web tags"
printf '%s' "$tags" | kp_py -c '
import json, sys
tags = set(json.load(sys.stdin).get("tags") or [])
good, missing, crash = sys.argv[1:4]
if good not in tags or crash not in tags:
    sys.exit("registry lacks %s or %s: %s" % (good, crash, sorted(tags)))
if missing in tags:
    sys.exit("registry holds %s, which fault A needs to be missing: %s" % (missing, sorted(tags)))
' "$S14_GOOD_TAG" "$S14_MISSING_TAG" "$S14_CRASH_TAG" || die "registry tags are wrong: $tags"
log "registry tags: $tags"

# ------------------------------------------------------------------ the nodes reach it at localhost:NodePort
sed -e "s|@NODEPORT@|$S14_REGISTRY_PORT|g" -e "s|@REGISTRY_IP@|$registry_ip|g" \
  "$SCENARIO_DIR/manifests/registry.yaml.tmpl" | kc apply -f -
node_pull_path_ok() {
  local n code
  for n in $(kind_nodes); do
    code="$(docker exec "$n" curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://localhost:$S14_REGISTRY_PORT/v2/" 2>/dev/null | tr -d '\r')" || code=000
    [ "$code" = 200 ] || return 1
  done
}
wait_until 60 3 node_pull_path_ok || die "a node cannot reach the registry at localhost:$S14_REGISTRY_PORT (NodePort -> $registry_ip:5000)"
log "every node reaches the registry at localhost:$S14_REGISTRY_PORT"

# ------------------------------------------------------------------ workload
sed -e "s|@IMAGE@|$S14_IMAGE_REPO:$S14_GOOD_TAG|g" "$SCENARIO_DIR/manifests/s14.yaml.tmpl" | kc apply -f -
kc -n "$S14_NAMESPACE" rollout status "deployment/$S14_DEPLOYMENT" --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 5 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "precondition not healthy after ${SETUP_TIMEOUT_S}s"
}

# ------------------------------------------------------------------ provenance
digest_of() { docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$1" 2>/dev/null | tr -d '\r' | grep -m1 "^$S14_IMAGE_REPO@" || true; }
kp_kubepulse_images "$RUN_DIR/artifacts/kubepulse-images.tsv"
kp_py "$KP_JSON_PY" object --pretty \
  "variant=$S14_VARIANT" "registry.container=$S14_REGISTRY_CONTAINER" "registry.image=$REGISTRY_IMAGE" \
  "registry.kind_network_ip=$registry_ip" "registry.port=$S14_REGISTRY_PORT" "registry.tags:=$tags" \
  "images.v1=$(digest_of "$S14_IMAGE_REPO:$S14_GOOD_TAG")" "images.v3=$(digest_of "$S14_IMAGE_REPO:$S14_CRASH_TAG")" \
  "images.base=$PROBE_IMAGE" "gap.resolve_after_minutes:=$resolve_min" "gap.required_s:=$gap" "gap.waited_s:=$waited" \
  "cluster_created_by_run:=$created" "token_set:=$([ -n "${KUBEPULSE_DASHBOARD_TOKEN:-}" ] && echo true || echo false)" \
  >"$RUN_DIR/artifacts/s14-setup.json"
log "S14 precondition ready on $KCTX (variant $S14_VARIANT)"
