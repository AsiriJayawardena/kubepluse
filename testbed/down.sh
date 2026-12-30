#!/usr/bin/env bash
# testbed/down.sh <profile>: delete the profile's kind cluster and its private kubeconfig.
# Refuses any cluster whose name does not start with kubepulse- (load_profile also enforces it).
set -euo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
KP_LOG_TAG=down

[ $# -eq 1 ] || die "usage: testbed/down.sh <profile>"
load_profile "$1"
case "$CLUSTER_NAME" in
  kubepulse-*) ;;
  *) die "refusing to delete cluster '$CLUSTER_NAME': not named kubepulse-*" ;;
esac
require_sandbox_context "$KCTX"
require_cmd docker
docker_daemon_up || die "the Docker daemon is not reachable"

if kind_cluster_exists; then
  log "deleting kind cluster $CLUSTER_NAME (context $KCTX)"
  # A busy Docker may not confirm in time that a node has stopped. The same command then works a moment later.
  kind_cmd delete cluster --name "$CLUSTER_NAME" || {
    warn "the first try failed; trying once more in 15 s"
    sleep 15
    kind_cmd delete cluster --name "$CLUSTER_NAME"
  }
else
  log "no kind cluster named $CLUSTER_NAME; nothing to delete"
fi
rm -rf "$KP_ROOT/.cache/kind/$CLUSTER_NAME"
log "done"
