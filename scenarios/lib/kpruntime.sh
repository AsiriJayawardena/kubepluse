# shellcheck shell=bash
# scenarios/lib/kpruntime.sh: helpers shared by the runtime scenarios (S4, S5, S7, S8). Source it
# after testbed/lib.sh, the scenario's scenario.env, load_profile, require_sandbox_context and
# scenarios/lib/kpcore.sh: every cluster call goes through kc (context-pinned),
# scenarios/lib/kpruntime.py with --context "$KCTX", or kp_node_exec (a docker exec into a node
# container that is first checked to belong to this sandbox kind cluster).
#
# KubePulse access is the same as kpcore.sh: a port-forward to core, the token from
# KUBEPULSE_DASHBOARD_TOKEN only (never read, printed or written by these scripts).

KPRUNTIME_PY="$KP_ROOT/scenarios/lib/kpruntime.py"

# kpruntime SUBCOMMAND ARGS...: scenarios/lib/kpruntime.py pinned to $KCTX and the KubePulse namespace.
kpruntime() {
  local sub="$1"
  shift
  case "$sub" in
    selftest) kp_py "$KPRUNTIME_PY" selftest ;;
    *) kp_py "$KPRUNTIME_PY" "$sub" --context "$KCTX" --namespace-kp "$KP_NAMESPACE" --svc "$KP_CORE_SVC" "$@" ;;
  esac
}

# kp_runtime_setting DOTTED_KEY: one intelligence.runtime value from core's rendered config (the
# config.md default when it cannot be read), for example rollout.stepHorizonWindows.
kp_runtime_setting() {
  kpruntime runtime-config 2>/dev/null | kp_py "$KP_JSON_PY" get - "$1" "" | tr -d '\r'
}

# kpruntime_watch_start MODE MAX_S [WATCH-FLAGS...]: start the runtime watcher in the background
# (output to files, so it never holds the runner's log pipe) and wait for its baseline.
kpruntime_watch_start() {
  local run_dir dir i mode="$1" max_s="$2"
  shift 2
  run_dir="$(kp_run_dir)"
  dir="$run_dir/artifacts/runtime-watch"
  mkdir -p "$dir"
  rm -f "$dir/stop" "$dir/baseline.json" "$dir/watch.json"
  kpruntime watch --run-dir "$run_dir" --mode "$mode" --max-s "$max_s" "$@" \
    >"$dir/watch.out" 2>"$dir/watch.log" </dev/null &
  printf '%s\n' "$!" >"$dir/pid"
  i=0
  while [ ! -s "$dir/baseline.json" ]; do
    i=$((i + 1))
    if [ "$i" -gt 60 ]; then
      warn "the runtime watcher has no baseline after 60 s (see $dir/watch.log)"
      return 1
    fi
    sleep 1
  done
  log "runtime watcher running (pid $(cat "$dir/pid"), mode $mode)"
}

# kpruntime_watch_stop: ask a running watcher to stop and wait up to 40 s.
kpruntime_watch_stop() {
  local dir i
  dir="$(kp_run_dir)/artifacts/runtime-watch"
  [ -f "$dir/pid" ] || return 0
  if [ -f "$dir/watch.json" ] && grep -q '"stopped_at"' "$dir/watch.json" 2>/dev/null; then
    return 0
  fi
  date -u +%Y-%m-%dT%H:%M:%SZ >"$dir/stop"
  i=0
  while ! grep -q '"stopped_at"' "$dir/watch.json" 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -le 40 ] || {
      warn "the runtime watcher did not stop within 40 s"
      return 1
    }
    sleep 1
  done
}

# kp_node_exec NODE CMD...: docker exec into a node container of this sandbox kind cluster. The
# guard hook does not cover docker, so the container is checked first (kp_node_container_check:
# named after the cluster, listed by `kind get nodes`, carrying the kind cluster label).
kp_node_exec() {
  local node="$1"
  shift
  kp_node_container_check "$node"
  docker exec "$node" "$@"
}

# kp_node_cp SRC NODE DEST: docker cp a local file into a checked node container.
kp_node_cp() {
  local src="$1" node="$2" dest="$3"
  kp_node_container_check "$node"
  docker cp "$(kp_native_path "$src")" "$node:$dest"
}

# kp_no_open_incident ENTITY TYPE: 0 when no incident is open on ENTITY (API, with the token), or,
# without the token, when core's open count of TYPE is 0 (metrics: the type, any entity).
kp_no_open_incident() {
  local n
  n="$(kpruntime open-incidents --entity "$1" --type "$2" 2>/dev/null | kp_py "$KP_JSON_PY" get - open "" | tr -d '\r')"
  case "$n" in 0 | 0.0) return 0 ;; *) return 1 ;; esac
}

# kp_mark_fault NAME: remember (epoch seconds, per cluster) when NAME's fault was last injected.
kp_mark_fault() {
  mkdir -p "$(kp_scn_cache_dir)"
  date -u +%s >"$(kp_scn_cache_dir)/$1-last-fault"
}

# kp_wait_entity_gap NAME: wait until 2 x incidents.resolveAfterMinutes + 60 s have passed since
# NAME's last fault on this cluster. Runs on one cluster share their incident entity, and an
# incident that would open again within resolveAfterMinutes of resolving re-opens the old one
# (data-formats section 9, "Re-open"); waiting this long makes every fault run open a new incident
# (the S14 precedent).
kp_wait_entity_gap() {
  local f last gap now left
  f="$(kp_scn_cache_dir)/$1-last-fault"
  [ -f "$f" ] || return 0
  last="$(tr -d '\r\n' <"$f")"
  case "$last" in '' | *[!0-9]*) return 0 ;; esac
  gap=$(($(kp_incident_setting resolveAfterMinutes 10) * 120 + 60))
  now="$(date -u +%s)"
  left=$((last + gap - now))
  if [ "$left" -gt 0 ]; then
    log "the last $1 fault on this cluster was $((now - last))s ago; waiting ${left}s so the next incident opens new (2 x resolveAfterMinutes + 60 s)"
    sleep "$left"
  fi
}
