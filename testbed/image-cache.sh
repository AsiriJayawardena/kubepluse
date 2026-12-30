#!/usr/bin/env bash
# testbed/image-cache.sh up|down: a download cache for Docker Hub next to the kind clusters.
# Every fresh cluster pulls its images again on every node, and Docker Hub limits how often one address may
# pull. Runs that make many clusters (scenarios/remediate-matrix.sh, E3) start this once, and then:
#   export KP_IMAGE_CACHE=kubepulse-image-cache:5000   (read by testbed/up.sh)
# The images are the same: a digest is checked by the node, and a tag is asked for at Docker Hub every time.
# `down` removes the container and what it stored. Both act on the container with this script's label only.
set -euo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
KP_LOG_TAG=image-cache
NAME=kubepulse-image-cache
LABEL=io.kubepulse.testbed=image-cache
# Multi-arch index digest of registry:2.8.3, as pinned for S14 (scenarios/S14-bad-image/scenario.env).
IMAGE=registry:2.8.3@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373

require_cmd docker
docker_daemon_up || die "the Docker daemon is not reachable"
owned() { [ -n "$(docker ps -aq --filter "name=^$NAME\$" --filter "label=$LABEL")" ]; }

case "${1:-}" in
  up)
    if owned; then
      docker start "$NAME" >/dev/null
    else
      # The network kind uses. kind takes one that exists.
      docker network inspect kind >/dev/null 2>&1 || docker network create -d bridge \
        -o com.docker.network.bridge.enable_ip_masquerade=true -o com.docker.network.driver.mtu=1500 kind >/dev/null
      docker run -d --name "$NAME" --label "$LABEL" --restart unless-stopped --network kind \
        -e REGISTRY_PROXY_REMOTEURL=https://registry-1.docker.io "$IMAGE" >/dev/null
    fi
    log "ready: export KP_IMAGE_CACHE=$NAME:5000"
    ;;
  down)
    if owned; then
      docker rm -f -v "$NAME" >/dev/null
      log "removed $NAME"
    else
      log "no $NAME to remove"
    fi
    ;;
  *) die "usage: testbed/image-cache.sh up|down" ;;
esac
