#!/usr/bin/env bash
# c24, one look at the node and the ledger: exit 0 both are up, 10 both are down, 11 one of them, 2 when it could
# not be read. It asks the API server, which the stopped worker does not affect.
set -uo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c24/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c24-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=experiments/e3/cases/c24/node.sh
. "$CASE_DIR/node.sh"

doc="$(kc get nodes,pods --all-namespaces -o json 2>/dev/null)" || {
  kp_py "$KP_JSON_PY" object --ts "metric=node_up" "value:=null" "state=error" "error=kubectl get failed"
  exit 2
}
printf "%s\n" "$doc" | kp_py -c '
import json, sys
node, app = sys.argv[1:3]
items = json.load(sys.stdin)["items"]
def ready(obj):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in (obj.get("status") or {}).get("conditions") or [])
up = any(i["kind"] == "Node" and i["metadata"]["name"] == node and ready(i) for i in items)
runs = any(i["kind"] == "Pod" and (i["metadata"].get("labels") or {}).get("app") == app and ready(i) for i in items)
state, code = ("healthy", 0) if up and runs else ("degraded", 11) if up or runs else ("impacted", 10)
print(json.dumps({"metric": "node_up", "value": int(up), "state": state, "node": node, "app_ready": runs}))
sys.exit(code)
' "$(fast_node)" "$APP"
