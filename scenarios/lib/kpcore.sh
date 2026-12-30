# shellcheck shell=bash
# scenarios/lib/kpcore.sh: helpers shared by the incident scenarios (S14, S15). Source it after
# testbed/lib.sh, the scenario's scenario.env, load_profile and require_sandbox_context: every
# cluster call goes through kc (context-pinned) or scenarios/lib/kpcore.py with --context "$KCTX".
#
# KubePulse access (kpcore.py): a port-forward to the core Service. The API needs the dashboard
# token, which these scripts never read: kpcore.py takes it from KUBEPULSE_DASHBOARD_TOKEN when the
# user exported it, and otherwise uses only core's metrics (8081) and /readyz.

KP_NAMESPACE="${KP_NAMESPACE:-kubepulse-system}"
KP_AGENT_NAMESPACE="${KP_AGENT_NAMESPACE:-kubepulse-agent}"
KP_CORE_SVC="${KP_CORE_SVC:-kubepulse-core}"
KPCORE_PY="$KP_ROOT/scenarios/lib/kpcore.py"

# kp_run_dir: the runner's run directory, or a scratch directory under .cache/ for standalone use.
kp_run_dir() {
  if [ -n "${KP_RUN_DIR:-}" ]; then
    printf '%s\n' "$KP_RUN_DIR"
  else
    printf '%s\n' "$KP_ROOT/.cache/scenarios/${SCENARIO_ID:-scenario}"
  fi
}

# KP_WITHOUT_KUBEPULSE=1 (set only by scenarios/remediate.sh): the remediation harness judges a fix on a
# cluster that must not have KubePulse, so a scenario's setup.sh neither installs it nor asks it anything.
KP_WITHOUT_KUBEPULSE="${KP_WITHOUT_KUBEPULSE:-0}"

# kpcore SUBCOMMAND ARGS...: scenarios/lib/kpcore.py pinned to $KCTX and the KubePulse namespace.
kpcore() {
  local sub="$1"
  shift
  [ "$KP_WITHOUT_KUBEPULSE" != 1 ] || return 1
  case "$sub" in
    amend) kp_py "$KPCORE_PY" amend "$@" ;;
    *) kp_py "$KPCORE_PY" "$sub" --context "$KCTX" --namespace-kp "$KP_NAMESPACE" --svc "$KP_CORE_SVC" "$@" ;;
  esac
}

# kpcore_token_note: say whether the API-level checks can run, and how the user enables them.
# Never reads the token or the Secret.
kpcore_token_note() {
  [ "$KP_WITHOUT_KUBEPULSE" != 1 ] || return 0
  if [ -n "${KUBEPULSE_DASHBOARD_TOKEN:-}" ]; then
    log "KUBEPULSE_DASHBOARD_TOKEN is set: API-level checks will run (the token is passed to kpcore.py through the environment only)"
    return 0
  fi
  log "KUBEPULSE_DASHBOARD_TOKEN is not set: API-level checks (incident detail, linked changes, rollback, Event triggers, analysis) will be skipped and recorded as skipped"
  cat >&2 <<EOF
  To run them, read the dashboard token yourself and export it before the run (the scripts never read it):
    export KUBEPULSE_DASHBOARD_TOKEN="\$(kubectl --context $KCTX -n $KP_NAMESPACE get secret kubepulse-dashboard-token -o jsonpath='{.data.token}' | base64 -d)"
EOF
}

# kp_mark_cluster_created: remember that this run created the cluster, so cleanup.sh deletes it.
# A reused cluster (for example kubepulse-default with KubePulse installed) is never deleted.
kp_mark_cluster_created() {
  local dir
  dir="$(kp_run_dir)"
  mkdir -p "$dir"
  printf '%s\n' "$CLUSTER_NAME" >"$dir/.cluster-created-by-run"
}

# kp_cluster_created_by_run: 0 when kp_mark_cluster_created ran for this cluster in this run.
kp_cluster_created_by_run() {
  local f
  f="$(kp_run_dir)/.cluster-created-by-run"
  [ -f "$f" ] && [ "$(tr -d '\r\n' <"$f")" = "$CLUSTER_NAME" ]
}

# kp_scn_cache_dir: per-cluster scenario state; testbed/down.sh removes .cache/kind/<cluster>.
kp_scn_cache_dir() {
  printf '%s\n' "$KP_ROOT/.cache/kind/$CLUSTER_NAME/scenarios"
}

# kp_incident_setting NAME DEFAULT: an `incidents:` value from core's rendered config (ConfigMap
# <release>-core-config), else DEFAULT.
kp_incident_setting() {
  local v
  v="$(kc -n "$KP_NAMESPACE" get configmap "$KP_CORE_SVC-config" -o jsonpath='{.data.config\.yaml}' 2>/dev/null |
    tr -d '\r' | awk -v key="$1" '
      /^incidents:/ { inblock = 1; next }
      inblock && /^[^[:space:]]/ { inblock = 0 }
      inblock && $1 == key ":" { print $2; exit }')" || v=""
  case "$v" in
    '' | *[!0-9]*) printf '%s\n' "$2" ;;
    *) printf '%s\n' "$v" ;;
  esac
}

# kp_ensure_kubepulse CREATED: KubePulse must be installed and ready. On a cluster this run created
# (CREATED=true) it is installed from the working tree with the stand-in provider and token auth
# (hack/images.sh, testbed/llm-stub/up.sh, hack/install.sh); on a reused cluster a missing install
# is an error, because these scripts never install over someone's cluster.
kp_ensure_kubepulse() {
  local created="${1:-false}"
  if [ "$KP_WITHOUT_KUBEPULSE" = 1 ]; then
    log "KP_WITHOUT_KUBEPULSE=1: KubePulse is not installed on $KCTX"
    return 0
  fi
  if ! kc -n "$KP_NAMESPACE" get deployment "$KP_CORE_SVC" >/dev/null 2>&1; then
    if [ "$created" != true ]; then
      die "KubePulse is not installed on $KCTX. Install it first: make images CONTEXT=$KCTX && bash testbed/llm-stub/up.sh $KCTX && KUBEPULSE_EXTRA_VALUES=testbed/llm-stub/values.yaml bash hack/install.sh install $KCTX --dashboard-token"
    fi
    log "installing KubePulse on the fresh cluster $KCTX (images from the working tree, stand-in provider, token auth)"
    bash "$KP_ROOT/hack/images.sh" "$KCTX"
    bash "$KP_ROOT/testbed/llm-stub/up.sh" "$KCTX"
    KUBEPULSE_EXTRA_VALUES="$KP_ROOT/testbed/llm-stub/values.yaml" bash "$KP_ROOT/hack/install.sh" install "$KCTX" --dashboard-token
  fi
  kc -n "$KP_NAMESPACE" rollout status "deployment/$KP_CORE_SVC" --timeout=300s
  kc -n "$KP_AGENT_NAMESPACE" rollout status daemonset/kubepulse-agent --timeout=300s
  kc -n "$KP_AGENT_NAMESPACE" rollout status daemonset/kubepulse-canary --timeout=300s
  local m ready enabled running
  m="$(kpcore metrics 2>/dev/null | tr -d '\r')" || m=""
  [ -n "$m" ] || die "cannot reach KubePulse core through a port-forward"
  IFS="$(printf '\t')" read -r ready enabled running <<EOF
$(printf '%s' "$m" | kp_py "$KP_JSON_PY" fields - readyz_ready readyz_incidents.enabled readyz_incidents.running | tr -d '\r')
EOF
  [ "$ready" = true ] || die "KubePulse core is not ready (/readyz ready=$ready)"
  [ "$enabled" = true ] && [ "$running" = true ] || die "KubePulse incidents are not enabled and running (/readyz checks.incidents enabled=$enabled running=$running)"
  log "KubePulse core ready; incident loop enabled and running"
  if [ "$created" = true ]; then
    kp_background_load
    kp_warmup "${KP_WARMUP_S:-0}"
  fi
}

# kp_background_load: with KP_BACKGROUND_LOAD=1, a small workload whose load changes (background-load.yaml
# beside this file) runs from before the warm-up to the end of the run, so that the detectors learn and are
# scored on a cluster that is not idle. Only on a cluster this run created. 0 = none, the default.
kp_background_load() {
  case "${KP_BACKGROUND_LOAD:-0}" in
    0) return 0 ;;
    1) ;;
    *) die "KP_BACKGROUND_LOAD must be 0 or 1" ;;
  esac
  log "starting the background load (KP_BACKGROUND_LOAD=1): namespace background-load"
  kc apply -f "$KP_ROOT/scenarios/lib/background-load.yaml"
  kc -n background-load rollout status deployment/web --timeout=300s
  kc -n background-load rollout status deployment/client --timeout=300s
}

# kp_warmup SECONDS: hold a freshly installed KubePulse on the healthy cluster before the scenario
# starts (experiments/e2: holt-winters and isolation-forest score nothing until a refit has seen
# min_history_minutes of history, 120 at the defaults). 0 = no warm-up, the default. Every 5 minutes
# it records which models exist (kp_detector_models). The healthy time counts as false-positive
# exposure, so it is marked with the events warmup_start and warmup_done.
kp_warmup() {
  local total="$1" dir t0 left
  case "$total" in '' | *[!0-9]*) die "KP_WARMUP_S must be a number of seconds" ;; esac
  [ "$total" -gt 0 ] || return 0
  dir="$(kp_run_dir)/artifacts/warmup"
  mkdir -p "$dir"
  if [ -n "${KP_EVENTS:-}" ]; then emit_event "$KP_EVENTS" warmup_start "duration_s:=$total"; fi
  log "warming up for ${total}s on the healthy cluster (KP_WARMUP_S), so every detector can fit its models"
  t0="$(date -u +%s)"
  while :; do
    left=$((t0 + total - $(date -u +%s)))
    [ "$left" -gt 0 ] || break
    if [ "$left" -gt 300 ]; then sleep 300; else sleep "$left"; fi
    kp_detector_models "$dir" || warn "could not read the detectors' model metadata"
  done
  if [ -n "${KP_EVENTS:-}" ]; then emit_event "$KP_EVENTS" warmup_done "duration_s:=$total"; fi
  log "warm-up done: $(tail -n 1 "$dir/models.jsonl" 2>/dev/null)"
}

# kp_detector_models DIR: copy the detectors' model metadata out of the core pod (counts, medians and
# fit times; no cluster data beyond node and feature names) and append one summary line to
# DIR/models.jsonl.
kp_detector_models() {
  local dir="$1" d
  mkdir -p "$dir"
  for d in holt-winters isolation-forest; do
    # shellcheck disable=SC2016 # expanded by the pod's shell
    kc -n "$KP_NAMESPACE" exec "deployment/$KP_CORE_SVC" -c core -- \
      sh -c 'cat /var/lib/kubepulse-core/models/"$1"/*/metadata.json 2>/dev/null || true' models "$d" \
      >"$dir/$d.json" 2>/dev/null || return 1
  done
  kp_py "$KP_ROOT/scenarios/lib/kpruntime.py" models --dir "$(kp_native_path "$dir")" | tr -d '\r' >>"$dir/models.jsonl"
}

# kp_open_incidents TYPE: core's open incident count of TYPE (metrics), or empty when unreachable.
kp_open_incidents() {
  [ "$KP_WITHOUT_KUBEPULSE" != 1 ] || return 0
  kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - "metrics.open.$1" "" | tr -d '\r'
}

# kpcore_watch_start MODE EXPECT_TYPES ENTITY MAX_S [WATCH-FLAGS...]: start the incident watcher in
# the background (its output goes to files, so it never holds the runner's log pipe) and wait for
# its baseline. Extra flags go to `kpcore.py watch` (for example --agent-cluster NAME).
kpcore_watch_start() {
  local run_dir dir i mode="$1" types="$2" entity="$3" max_s="$4"
  shift 4
  run_dir="$(kp_run_dir)"
  dir="$run_dir/artifacts/incident-watch"
  mkdir -p "$dir"
  rm -f "$dir/stop" "$dir/baseline.json" "$dir/watch.json"
  kpcore watch --run-dir "$run_dir" --mode "$mode" --expect-types "$types" --entity "$entity" --max-s "$max_s" "$@" \
    >"$dir/watch.out" 2>"$dir/watch.log" </dev/null &
  printf '%s\n' "$!" >"$dir/pid"
  i=0
  while [ ! -s "$dir/baseline.json" ]; do
    i=$((i + 1))
    if [ "$i" -gt 40 ]; then
      warn "the incident watcher has no baseline after 40 s (see $dir/watch.log)"
      return 1
    fi
    sleep 1
  done
  log "incident watcher running (pid $(cat "$dir/pid"), mode $mode, expect '${types:-none}', entity '${entity:-any}')"
}

# kpcore_watch_stop: ask a running watcher to stop and wait up to 30 s.
kpcore_watch_stop() {
  local dir i
  dir="$(kp_run_dir)/artifacts/incident-watch"
  [ -f "$dir/pid" ] || return 0
  if [ -f "$dir/watch.json" ] && grep -q '"stopped_at"' "$dir/watch.json" 2>/dev/null; then
    return 0
  fi
  date -u +%Y-%m-%dT%H:%M:%SZ >"$dir/stop"
  i=0
  while ! grep -q '"stopped_at"' "$dir/watch.json" 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -le 30 ] || {
      warn "the incident watcher did not stop within 30 s"
      return 1
    }
    sleep 1
  done
}

# kp_kubepulse_images FILE: the deployed KubePulse images and image IDs (provenance for the run).
kp_kubepulse_images() {
  {
    kc -n "$KP_NAMESPACE" get pods -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.image}{"\t"}{.imageID}{"\n"}{end}{end}' 2>/dev/null
    kc -n "$KP_AGENT_NAMESPACE" get pods -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.image}{"\t"}{.imageID}{"\n"}{end}{end}' 2>/dev/null
  } | tr -d '\r' | sort -u >"$1"
}

# kp_node_container_check NODE: refuse unless NODE is a node container of this kind cluster
# (`kind get nodes --name $CLUSTER_NAME` and the io.x-k8s.kind.cluster label). The guard hook does
# not cover docker, so every docker stop/start of a node goes through this check.
kp_node_container_check() {
  local node="$1" label
  case "$node" in
    "$CLUSTER_NAME"-*) ;;
    *) die "refusing: container '$node' is not named after the sandbox cluster $CLUSTER_NAME" ;;
  esac
  kind_nodes | grep -qx -- "$node" || die "refusing: '$node' is not a node of kind cluster $CLUSTER_NAME (kind get nodes --name $CLUSTER_NAME)"
  label="$(docker inspect -f '{{index .Config.Labels "io.x-k8s.kind.cluster"}}' "$node" 2>/dev/null | tr -d '\r')" || label=""
  [ "$label" = "$CLUSTER_NAME" ] || die "refusing: container '$node' carries kind cluster label '$label', not $CLUSTER_NAME"
}

# kp_container_running NAME: 0 when the docker container is running.
kp_container_running() {
  [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null | tr -d '\r')" = true ]
}
