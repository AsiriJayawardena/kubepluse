#!/usr/bin/env bash
# S7 verify: is the workload being OOM-killed? (docs/specs/scenarios.md, S7: "oom_kills_rate > 0 or
# MemoryPressure=True")
#
# Vantage point: the API server (pod and node status), which the fault does not touch. An OOMKilled
# termination is current when it finished less than S7_OOM_RECENT_S ago, or while the container
# waits in CrashLoopBackOff after it (back-off reaches 5 minutes, so a crash loop never looks
# healthy between restarts).
#
# Prints one JSON line {"ts","metric","value","state",...}; value is the number of s7-mem containers
# with a current OOMKilled termination. Exit codes: 0 healthy (every container running and ready,
# none OOM-killed recently, no MemoryPressure), 10 impacted (value > 0, or MemoryPressure=True on the
# pod's node), 11 degraded (anything else, such as a pod not running yet), 2 probe error.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S7-memory-oom/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S7-verify
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

METRIC=oom_kills
fail() {
  kp_py "$KP_JSON_PY" object --ts "metric=$METRIC" "value:=null" "state=error" "error=$1"
  exit 2
}
pods_doc="$(kc -n "$S7_NAMESPACE" get pods -l "$S7_SELECTOR" -o json 2>/dev/null)" || fail "kubectl get pods failed"
nodes_doc="$(kc get nodes -o json 2>/dev/null)" || fail "kubectl get nodes failed"
printf '%s\n%s\n' "$pods_doc" "$nodes_doc" | kp_py -c '
import datetime, json, re, sys

metric, recent_s = sys.argv[1], float(sys.argv[2])
now = datetime.datetime.now(datetime.timezone.utc)
ts = now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)
dec = json.JSONDecoder()
text = sys.stdin.read().lstrip()
pods, end = dec.raw_decode(text)
nodes, _ = dec.raw_decode(text[end:].lstrip())

def parse(v):
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", v or "")
    return datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc) if m else None

pressure = {}
for n in nodes.get("items") or []:
    for c in (n.get("status") or {}).get("conditions") or []:
        if c.get("type") == "MemoryPressure":
            pressure[n["metadata"]["name"]] = c.get("status") == "True"
items = [p for p in pods.get("items") or [] if not (p.get("metadata") or {}).get("deletionTimestamp")]
current, rows, all_ok, mp = 0, [], bool(items), False
for p in items:
    node = (p.get("spec") or {}).get("nodeName")
    mp = mp or pressure.get(node, False)
    statuses = (p.get("status") or {}).get("containerStatuses") or []
    if not statuses:
        all_ok = False
    for cs in statuses:
        st, last = cs.get("state") or {}, (cs.get("lastState") or {}).get("terminated") or {}
        term = st.get("terminated") or {}
        waiting = (st.get("waiting") or {}).get("reason")
        fin = parse(last.get("finishedAt"))
        age = (now - fin).total_seconds() if fin else None
        is_oom = term.get("reason") == "OOMKilled" or (last.get("reason") == "OOMKilled" and ((age is not None and age < recent_s) or waiting == "CrashLoopBackOff"))
        current += 1 if is_oom else 0
        if not (cs.get("ready") and "running" in st):
            all_ok = False
        rows.append({"pod": p["metadata"]["name"], "node": node, "restarts": cs.get("restartCount"), "ready": cs.get("ready"),
                     "waiting": waiting, "last_reason": last.get("reason"), "last_finished_age_s": round(age) if age is not None else None})
line = {"ts": ts, "metric": metric, "value": current, "memory_pressure": mp, "containers": rows}
if current > 0 or mp:
    line["state"] = "impacted"; code = 10
elif all_ok:
    line["state"] = "healthy"; code = 0
else:
    line["state"] = "degraded"; code = 11
print(json.dumps(line, separators=(",", ":")))
sys.exit(code)
' "$METRIC" "$S7_OOM_RECENT_S"
