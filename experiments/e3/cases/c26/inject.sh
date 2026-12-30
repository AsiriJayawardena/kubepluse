#!/usr/bin/env bash
# c26, the change: the registry is down, and nobody has noticed yet. Then the team gives the pods a label for the
# season, which is harmless and replaces them. The nodes no longer have the image: the kubelet cleans up images
# that no pod uses, and here it is done by hand, so that the case does not depend on how full a disk is.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c26/scenario.env
. "$CASE_DIR/scenario.env"
KP_LOG_TAG=c26-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/c26/registry.sh
. "$CASE_DIR/registry.sh"

registry_off || die "the registry $REGISTRY_NAME could not be stopped"
kc apply -f "$(kp_native_path "$CASE_DIR/release/shelf-labels.yaml")"
no_copy_ready() {
  kc -n "$APP_NAMESPACE" get deployments.apps -o json | kp_py -c '
import json, sys
app = next(i for i in json.load(sys.stdin)["items"] if i["metadata"]["name"] == sys.argv[1])
sys.exit(1 if app["status"].get("readyReplicas") else 0)' "$APP"
}
wait_until 90 2 no_copy_ready || die "the old copies did not end"
for node in $(kind_nodes); do
  docker exec "$node" crictl rmi "$APP_IMAGE" >/dev/null 2>&1 || true
done
