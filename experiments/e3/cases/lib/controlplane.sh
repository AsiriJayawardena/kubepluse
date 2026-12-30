# shellcheck shell=bash
# experiments/e3/cases/lib/controlplane.sh: what kubeadm 1.24 changes on control-plane nodes, done by hand on a
# 1.23 cluster (KEP-2067; the KB entries k8s-1.24-kubeadm-master-label-removed and
# k8s-1.24-kubeadm-control-plane-taint-added hold the sources). Source it after lib/case.sh.

CP_LABEL=node-role.kubernetes.io/control-plane
OLD_LABEL=node-role.kubernetes.io/master

# case_old_control_plane: kubeadm 1.23 gives control-plane nodes both labels and the old taint. Stop when this
# cluster does not have them, because the case would then be about something else.
case_old_control_plane() {
  local nodes
  nodes="$(kc get nodes -l "$CP_LABEL,$OLD_LABEL" -o name | tr -d '\r')"
  [ -n "$nodes" ] || die "no node has both labels $CP_LABEL and $OLD_LABEL"
  if ! kc get nodes -l "$CP_LABEL" -o json | kp_py -c '
import json, sys
key = sys.argv[1]
nodes = json.load(sys.stdin)["items"]
sys.exit(not nodes or not all(
    any(t["key"] == key and t["effect"] == "NoSchedule" for t in n["spec"].get("taints") or []) for n in nodes
))' "$OLD_LABEL"; then
    die "a control-plane node does not have the taint $OLD_LABEL:NoSchedule"
  fi
}

# case_label_gone: "true" when no node has the old label any more.
case_label_gone() {
  local left
  left="$(kc get nodes -l "$OLD_LABEL" -o name 2>/dev/null)" || return 1
  if [ -z "$left" ]; then echo true; else echo false; fi
}

# case_new_taint: "true" when every control-plane node has the new taint.
case_new_taint() {
  kc get nodes -l "$CP_LABEL" -o json 2>/dev/null | kp_py -c '
import json, sys
key = sys.argv[1]
nodes = json.load(sys.stdin)["items"]
print("true" if nodes and all(any(t["key"] == key for t in n["spec"].get("taints") or []) for n in nodes) else "false")
' "$CP_LABEL" | tr -d '\r'
}

# case_on_control_plane WORKLOAD_JSON KIND/NS/NAME: exit 0 when every control-plane node runs a ready pod of the
# workload. WORKLOAD_JSON is the file that rem_workload has read (its TMP_DIR/workload.json).
case_on_control_plane() {
  kp_py -c '
import json, sys
kind, namespace, name = sys.argv[2].split("/")
items = json.load(open(sys.argv[1], encoding="utf-8"))["items"]
def owned(obj, uids):
    return any(o.get("uid") in uids for o in obj["metadata"].get("ownerReferences") or [])
uids = {i["metadata"]["uid"] for i in items if (i["kind"], i["metadata"].get("namespace"), i["metadata"]["name"]) == (kind, namespace, name)}
uids |= {i["metadata"]["uid"] for i in items if i["kind"] == "ReplicaSet" and owned(i, uids)}
def ready(pod):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions") or [])
nodes = {i["spec"].get("nodeName") for i in items if i["kind"] == "Pod" and owned(i, uids) and ready(i)}
planes = {i["metadata"]["name"] for i in items if i["kind"] == "Node" and sys.argv[3] in (i["metadata"].get("labels") or {})}
sys.exit(0 if planes and planes <= nodes else 1)
' "$(kp_native_path "$1")" "$2" "$CP_LABEL"
}
