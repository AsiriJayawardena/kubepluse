# shellcheck shell=bash
# experiments/e3/cases/lib/stuck.sh: a verify.sh for any kind of workload. case_rollout (lib/case.sh) looks at the
# versions of a Deployment, which a DaemonSet does not have. Source it after scenarios/lib/kpremediate.sh.

# case_stuck TMP_DIR KIND/NS/NAME LABEL STALL_S: prints one JSON line. Returns 0 when the workload is complete, 10
# when it is not and its newest pod (by the label, key=value) is at least STALL_S old, 11 when that pod is younger,
# 2 when the cluster could not be read.
case_stuck() {
  local rc
  rem_workload "$1" "$2" >"$1/line"
  rc=$?
  if [ "$rc" -ne 10 ]; then
    cat "$1/line"
    return "$rc"
  fi
  kp_py -c '
import datetime, json, sys
name, label, stall = sys.argv[2].split("/"), sys.argv[3].split("="), int(sys.argv[4])
items = json.load(open(sys.argv[1], encoding="utf-8"))["items"]
made = [
    datetime.datetime.strptime(i["metadata"]["creationTimestamp"], "%Y-%m-%dT%H:%M:%SZ") for i in items
    if i["kind"] == "Pod" and i["metadata"].get("namespace") == name[1]
    and (i["metadata"].get("labels") or {}).get(label[0]) == label[1]
]
now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
age = int((now - max(made)).total_seconds()) if made else 0
print(json.dumps({"metric": "newest_pod_age_s", "value": age, "state": "impacted" if age >= stall else "degraded"}))
sys.exit(10 if age >= stall else 11)
' "$(kp_native_path "$1/workload.json")" "$2" "$3" "$4"
}
