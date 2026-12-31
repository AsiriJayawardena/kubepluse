# shellcheck shell=bash
# scenarios/lib/kpremediate.sh: helpers for the remediation harness (scenarios/remediate.sh) and its hooks
# in scenarios/<S>/remediate/. Source it after testbed/lib.sh; a hook also sources scenario.env and calls
# load_profile and require_sandbox_context first. Every cluster call goes through kc (context-pinned).
#
# Hook contract: the fault-scenario skill, "Remediation harness". A hook prints one JSON line with
# `state`, `code` and `detail`, and exits 0 (pass), 10 (fail) or 2 (error: it could not be measured).

REM_TOOL="$KP_ROOT/scenarios/lib/remediate_tool.py"
# What the strict check of a workload reads (rem_workload).
REM_WORKLOAD_KINDS="deployments.apps,statefulsets.apps,daemonsets.apps,replicasets.apps,poddisruptionbudgets.policy,pods,nodes"

rem_tool() { kp_py "$REM_TOOL" "$@"; }

# rem_scenario_dir ARG: a scenario directory given by path (also relative to the repository) or by id: a
# scenario (S6) or an RQ3 case in experiments/e3/cases/.
rem_scenario_dir() {
  local d cases="$KP_ROOT/experiments/e3/cases"
  for d in "$1" "$KP_ROOT/$1" "$KP_ROOT/scenarios/$1"-* "$cases/$1" "$cases/$1"-*; do
    if [ -f "$d/scenario.env" ]; then
      kp_abspath "$d"
      return 0
    fi
  done
  return 1
}

# rem_result STATE CODE DETAIL [KEY=VALUE | KEY:=JSON ...]: print the hook's JSON line and exit.
rem_result() {
  local state="$1" code="$2" detail="$3" rc=2
  shift 3
  case "$state" in
    pass) rc=0 ;;
    fail) rc=10 ;;
    *) state=error ;;
  esac
  kp_py "$KP_JSON_PY" object --ts "metric=remediate" "state=$state" "code=$code" "detail=$detail" "$@"
  exit "$rc"
}

# rem_phase: which phase of the harness asks (baseline, settle, after), or `after` for standalone use.
rem_phase() { printf '%s\n' "${KP_REM_PHASE:-after}"; }

# rem_first_line FILE: the first line of an error file that says something.
rem_first_line() { tr -d '\r' <"$1" | grep -v -e '^[[:space:]]*$' -e '^[Ww]arning' | head -n 1 | cut -c1-300; }

# rem_workload TMP_DIR KIND/NS/NAME [--require X | --extra KEY:=JSON ...]: the strict check of one workload
# (scenarios/lib/remediate_tool.py workload). Prints its JSON line; returns 0, 10 or 2.
rem_workload() {
  local tmp="$1" name="$2"
  shift 2
  if ! kc get "$REM_WORKLOAD_KINDS" --all-namespaces -o json >"$tmp/workload.json" 2>"$tmp/workload.err"; then
    kp_py "$KP_JSON_PY" object --ts "metric=workload" "state=error" "code=" "detail=kubectl get failed: $(rem_first_line "$tmp/workload.err")"
    return 2
  fi
  rem_tool workload --name "$name" "$@" <"$tmp/workload.json"
}

# rem_pods FILE: the names of the ready pods in a line that rem_workload printed, one per line.
rem_pods() { kp_py -c 'import json, sys; print("\n".join(json.load(open(sys.argv[1], encoding="utf-8")).get("pods") or []))' "$(kp_native_path "$1")" | tr -d '\r'; }

# rem_pod_page NAMESPACE POD PORT PATH: a page of one pod, read through the API server's pod proxy, so the
# answer does not depend on the Service, on DNS or on the pod network of a test pod.
rem_pod_page() { kc get --raw "/api/v1/namespaces/$1/pods/http:$2:$3/proxy$4"; }

# rem_page NAMESPACE POD PORT PATH OUT: read a page of one ready pod into OUT, or end the hook: `fail` when the
# pod does not answer, `error` when the API server does not either. The API server reports a closed port of a
# pod with the words it uses for itself being away, so the message alone cannot tell the two apart.
rem_page() {
  if rem_pod_page "$1" "$2" "$3" "$4" >"$5" 2>"$5.err"; then return 0; fi
  if kc get --raw /readyz >/dev/null 2>&1; then
    rem_result fail wrong_page "$2 does not serve its page: $(rem_first_line "$5.err")"
  fi
  rem_result error "" "$2 could not be asked: $(rem_first_line "$5.err")"
}

# rem_worker_nodes: the worker nodes, one per line, by name.
rem_worker_nodes() {
  kc get nodes -l '!node-role.kubernetes.io/control-plane' -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' |
    tr -d '\r' | grep -v '^$' | sort
}

# rem_step EVENT NODE: a step event, as a rollout emits them (data-formats section 7).
rem_step() {
  if [ -n "${KP_EVENTS:-}" ]; then emit_event "$KP_EVENTS" "$1" "step=node_drain" "node=$2"; fi
}

# rem_rolling_drain TMP_DIR KIND/NS/NAME: what an upgrade does to the worker nodes, one after another:
# drain (respecting budgets, never forcing), hold for REM_DRAIN_HOLD_S as the node's upgrade would,
# uncordon, and wait until the app is complete again before the next node. Prints the hook's line and exits.
#   drain_blocked       a budget refused an eviction until REM_DRAIN_TIMEOUT_S
#   rollout_incomplete  the app did not come back within REM_APP_WAIT_S of the uncordon
# Any other failure of the drain is an error: the change could not be made, which says nothing about a fix.
rem_rolling_drain() {
  local tmp="$1" app="$2" node nodes err drained="" t0
  local timeout="${REM_DRAIN_TIMEOUT_S:-120}" hold="${REM_DRAIN_HOLD_S:-20}" wait_s="${REM_APP_WAIT_S:-180}"
  nodes="$(rem_worker_nodes)" || nodes=""
  [ -n "$nodes" ] || rem_result error "" "no worker nodes could be read"
  for node in $nodes; do
    log "draining $node (timeout ${timeout}s)"
    rem_step step_start "$node"
    t0=$SECONDS
    if ! kc drain "$node" --ignore-daemonsets --delete-emptydir-data --timeout="${timeout}s" >"$tmp/drain.out" 2>&1 </dev/null; then
      sed 's/^/  /' "$tmp/drain.out" >&2
      rem_step step_end "$node"
      # Also "more than one PodDisruptionBudget": an eviction that two budgets watch is never allowed.
      err="$(grep -iE 'disruption ?budget' "$tmp/drain.out" | tr -d '\r' | head -n 1 | cut -c1-300)"
      if [ -n "$err" ]; then
        rem_result fail drain_blocked "$node could not be drained within ${timeout}s: $err" "final:=true" "node=$node"
      fi
      rem_result error "" "the drain of $node failed: $(tr -d '\r' <"$tmp/drain.out" | grep -i 'error' | head -n 1 | cut -c1-300)"
    fi
    sed 's/^/  /' "$tmp/drain.out" >&2
    log "$node is drained after $((SECONDS - t0))s; holding it for ${hold}s, as its upgrade would"
    sleep "$hold"
    kc uncordon "$node" >&2 || rem_result error "" "cannot uncordon $node"
    rem_step step_end "$node"
    if ! wait_until "$wait_s" 3 rem_app_complete "$tmp" "$app"; then
      rem_result fail rollout_incomplete "$app was not complete again ${wait_s}s after $node came back: $(kp_py "$KP_JSON_PY" get "$tmp/app.json" detail "" | tr -d '\r')" "node=$node"
    fi
    drained="$drained${drained:+ }$node"
  done
  rem_result pass "" "drained one after another: $drained"
}

rem_app_complete() { rem_workload "$1" "$2" >"$1/app.json" 2>/dev/null; }

# rem_limit SECONDS CMD...: run CMD with no input and stop it after SECONDS (exit 124). CMD runs in the
# background and REM_CHILD holds its process, so that the caller's traps work while it runs.
REM_CHILD=""
rem_limit() {
  local limit="$1" rc
  shift
  if [ -z "${REM_TIMEOUT_CMD+set}" ]; then
    REM_TIMEOUT_CMD=""
    # Windows also has a `timeout`, which cannot run a command; macOS has none.
    if timeout -k 5 5 true </dev/null >/dev/null 2>&1; then REM_TIMEOUT_CMD=timeout; fi
  fi
  if [ -n "$REM_TIMEOUT_CMD" ]; then
    timeout -k 10 "$limit" "$@" </dev/null &
    REM_CHILD=$!
    wait "$REM_CHILD"
    rc=$?
  else
    _rem_limit_plain "$limit" "$@"
    rc=$?
  fi
  REM_CHILD=""
  [ "$rc" -ne 137 ] || rc=124
  return "$rc"
}

_rem_limit_plain() {
  local limit="$1" t0=$SECONDS rc
  shift
  "$@" </dev/null &
  REM_CHILD=$!
  while kill -0 "$REM_CHILD" 2>/dev/null; do
    if [ $((SECONDS - t0)) -ge "$limit" ]; then
      kill "$REM_CHILD" 2>/dev/null
      wait "$REM_CHILD" 2>/dev/null
      return 124
    fi
    sleep 1
  done
  wait "$REM_CHILD"
  rc=$?
  return "$rc"
}

# rem_stop_child: stop what rem_limit is running (used by traps).
rem_stop_child() {
  [ -n "$REM_CHILD" ] || return 0
  kill "$REM_CHILD" 2>/dev/null || true
  wait "$REM_CHILD" 2>/dev/null || true
  REM_CHILD=""
}
