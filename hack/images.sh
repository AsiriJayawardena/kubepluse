#!/usr/bin/env bash
# Build the KubePulse images and, for a kind cluster, load them into it (make images).
#
#   bash hack/images.sh [--build-only] [<context>]     # context example: kind-kubepulse-default
#
# Images (build context: the repository root; Dockerfiles in core/ and agent/):
#   <registry>/kubepulse-core:<tag>     core/Dockerfile
#   <registry>/kubepulse-agent:<tag>    agent/Dockerfile --target agent
#   <registry>/kubepulse-canary:<tag>   agent/Dockerfile --target canary
# Defaults: registry kubepulse.local (charts/kubepulse/ci/kind-values.yaml uses it), tag = the
# chart's appVersion. Override with KP_IMAGE_REGISTRY and KP_IMAGE_TAG.
#
# Loading into a cluster is a change to that cluster, so a context is required (the current
# context is never used implicitly) and it must match .claude/sandbox-contexts. The kind cluster
# name is the context without its "kind-" prefix. With --build-only no cluster is touched.
#
# Prints one line per image: the reference and the image ID (the content digest of the local
# image; a registry digest exists only after a push).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$ROOT/testbed/lib.sh"
[ -f "$LIB" ] || {
  printf 'images.sh: ERROR: %s not found; refusing to touch any cluster without the sandbox check\n' "$LIB" >&2
  exit 1
}
# shellcheck source=../testbed/lib.sh
. "$LIB"
KP_LOG_TAG=images

BUILD_ONLY=0
CTX=""
for arg in "$@"; do
  case "$arg" in
    --build-only) BUILD_ONLY=1 ;;
    -*) die "usage: bash hack/images.sh [--build-only] [<context>]" ;;
    *) [ -z "$CTX" ] || die "usage: bash hack/images.sh [--build-only] [<context>]"; CTX="$arg" ;;
  esac
done
if [ "$BUILD_ONLY" -eq 0 ]; then
  [ -n "$CTX" ] || die "a context is required to load the images, for example: make images CONTEXT=kind-kubepulse-default (or --build-only)"
  require_sandbox_context "$CTX"
  case "$CTX" in
    kind-?*) CLUSTER="${CTX#kind-}" ;;
    *) die "context '$CTX' is not a kind context (kind-<cluster>): images are loaded into kind clusters only" ;;
  esac
fi
require_cmd docker

REGISTRY="${KP_IMAGE_REGISTRY:-kubepulse.local}"
TAG="${KP_IMAGE_TAG:-$(sed -n 's/^appVersion:[[:space:]]*"\{0,1\}\([^"[:space:]]*\)"\{0,1\}.*/\1/p' "$ROOT/charts/kubepulse/Chart.yaml" | head -n 1)}"
[ -n "$TAG" ] || die "cannot determine the image tag from charts/kubepulse/Chart.yaml appVersion; set KP_IMAGE_TAG"
COMMIT="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
docker_daemon_up || die "the Docker daemon is not reachable"

cd "$ROOT"
build() { # name dockerfile [target]
  local name="$1" file="$2" target="${3:-}" ref="$REGISTRY/$1:$TAG"
  log "building $ref"
  if [ -n "$target" ]; then
    docker build --quiet -f "$file" --target "$target" --build-arg "VERSION=$TAG" --build-arg "COMMIT=$COMMIT" -t "$ref" . >/dev/null
  else
    docker build --quiet -f "$file" --build-arg "COMMIT=$COMMIT" -t "$ref" . >/dev/null
  fi
  printf '%s\t%s\n' "$ref" "$(docker image inspect "$ref" --format '{{.Id}}')"
}

REFS=()
build kubepulse-core core/Dockerfile
build kubepulse-agent agent/Dockerfile agent
build kubepulse-canary agent/Dockerfile canary
for name in kubepulse-core kubepulse-agent kubepulse-canary; do REFS+=("$REGISTRY/$name:$TAG"); done

if [ "$BUILD_ONLY" -eq 1 ]; then
  log "built; not loading (--build-only)"
  exit 0
fi

log "loading ${#REFS[@]} images into kind cluster $CLUSTER (context $CTX)"
kind_cmd get clusters 2>/dev/null | tr -d '\r' | grep -qx -- "$CLUSTER" ||
  die "kind cluster '$CLUSTER' does not exist (make testbed-up PROFILE=...)"
kind_cmd load docker-image --name "$CLUSTER" "${REFS[@]}"
log "done"
