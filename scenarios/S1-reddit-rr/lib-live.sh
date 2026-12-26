# shellcheck shell=bash
# S1 live variant (S1_LIVE=1; docs/specs/scenarios.md S1, "Live variant"): sourced by setup.sh,
# steps.sh, collect.sh and cleanup.sh after testbed/lib.sh, scenario.env, load_profile and
# require_sandbox_context. Every cluster call goes through kc or the context-pinned helpers, and
# every docker exec through kp_node_exec (a checked node container of this kind cluster).

# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"

S1_CRI_SOCKET=unix:///run/containerd/containerd.sock

# s1_cp_node: the single control-plane node (its name is also its container's).
s1_cp_node() {
  kc get nodes -l "$CP_SELECTOR" -o jsonpath='{.items[0].metadata.name}' | tr -d '\r'
}

# s1_static_images: "component=image" of the control-plane static pods, one per line.
s1_static_images() {
  kc -n kube-system get pods -l tier=control-plane \
    -o jsonpath='{range .items[*]}{.metadata.labels.component}{"="}{.spec.containers[0].image}{"\n"}{end}' | tr -d '\r' | sort
}

# s1_monitor: the RolloutMonitor name that setup recorded.
s1_monitor() { cat "$(kp_scn_cache_dir)/s1-monitor" 2>/dev/null | tr -d '\r\n'; }

# s1_kubeadm ARCH: print the path of the pinned kubeadm, downloaded once and checked by sha256.
s1_kubeadm() {
  local arch="$1" want bin url got
  case "$arch" in
    amd64) want="$S1_KUBEADM_SHA256_AMD64" ;;
    arm64) want="$S1_KUBEADM_SHA256_ARM64" ;;
    *) die "unsupported node architecture $arch" ;;
  esac
  bin="$KP_ROOT/.cache/kubeadm/$S1_K8S_TO/linux-$arch/kubeadm"
  if [ ! -f "$bin" ] || [ "$(kp_sha256 "$bin")" != "$want" ]; then
    mkdir -p "$(dirname "$bin")"
    url="https://dl.k8s.io/release/$S1_K8S_TO/bin/linux/$arch/kubeadm"
    log "downloading $url"
    kp_curl -o "$bin.part" "$url" || die "download of $url failed"
    got="$(kp_sha256 "$bin.part")"
    if [ "$got" != "$want" ]; then
      rm -f "$bin.part"
      die "kubeadm $S1_K8S_TO ($arch): sha256 $got, pinned $want"
    fi
    mv -f "$bin.part" "$bin"
  fi
  printf '%s\n' "$bin"
}

# s1_live_prepare NODE: put the pinned kubeadm into the control-plane node and pull every image the
# upgrade needs, long before the step, so the step itself does not wait for a registry.
s1_live_prepare() {
  local node="$1" arch bin n image
  arch="$(kp_node_exec "$node" uname -m | tr -d '\r')"
  case "$arch" in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; esac
  bin="$(s1_kubeadm "$arch")" || return 1
  kp_node_exec "$node" mkdir -p "$S1_NODE_STATE_DIR" || return 1
  kp_node_cp "$bin" "$node" "$S1_NODE_STATE_DIR/kubeadm" || return 1
  kp_node_exec "$node" chmod 0755 "$S1_NODE_STATE_DIR/kubeadm" || return 1
  log "pulling the $S1_K8S_TO control-plane images on $node, kube-proxy and pause on every node"
  kp_node_exec "$node" "$S1_NODE_STATE_DIR/kubeadm" config images pull \
    --kubernetes-version "$S1_K8S_TO" --cri-socket "$S1_CRI_SOCKET" || return 1
  for image in $(kp_node_exec "$node" "$S1_NODE_STATE_DIR/kubeadm" config images list \
    --kubernetes-version "$S1_K8S_TO" | tr -d '\r' | grep -E '/(kube-proxy|pause):'); do
    for n in $(kind_nodes); do
      kp_node_exec "$n" crictl pull "$image" >/dev/null || return 1
    done
  done
}

# s1_live_watch NODE: wait for a full reference period, create the RolloutMonitor, wait until core
# watches it, and write artifacts/s1-live-setup.json.
s1_live_watch() {
  local node="$1" run_dir window pre need base monitor ro rid from
  run_dir="$(kp_run_dir)"
  mkdir -p "$run_dir/artifacts" "$(kp_scn_cache_dir)"
  window="$(kp_runtime_setting windowSeconds)"
  pre="$(kp_runtime_setting rollout.preWindows)"
  case "$window$pre" in '' | *[!0-9]*) window=60 pre=30 ;; esac
  need=$((pre - 2)) # as S4: step mode's reference is the preWindows windows before the step
  s1_history_ok() {
    local m
    m="$(kpruntime history --feature probe_success:cross_node_pod --windows "$pre" --window-s "$window" 2>/dev/null |
      kp_py "$KP_JSON_PY" get - min "" | tr -d '\r')"
    case "$m" in '' | null | *[!0-9]*) return 1 ;; esac
    log "reference history: at least $m of $pre windows on every node (need $need)"
    [ "$m" -ge "$need" ]
  }
  if [ -n "${KUBEPULSE_DASHBOARD_TOKEN:-}" ]; then
    wait_until $(((pre + 5) * window)) "$window" s1_history_ok ||
      die "fewer than $need windows of cross-node probe history on some node; step mode would have no reference"
  else
    log "no token to check the history: waiting $((pre * window))s for a reference period"
    sleep $((pre * window))
  fi

  base="$(basename "$run_dir" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9-\n' '-' | sed 's/--*/-/g; s/^-//; s/-$//' | cut -c1-50)"
  monitor="s1-${base:-$(date -u +%Y%m%dt%H%M%S)}"
  monitor="${monitor%-}"
  cat >"$run_dir/artifacts/s1-rolloutmonitor.yaml" <<EOF
apiVersion: kubepulse.example.io/v1alpha1
kind: RolloutMonitor
metadata:
  name: $monitor
  labels:
    ${S1_MONITOR_LABEL%%=*}: ${S1_MONITOR_LABEL#*=}
    app.kubernetes.io/part-of: kubepulse-scenarios
spec:
  modes: [step, cohort, baseline]
EOF
  kc create -f "$(kp_native_path "$run_dir/artifacts/s1-rolloutmonitor.yaml")" || return 1
  printf '%s\n' "$monitor" >"$(kp_scn_cache_dir)/s1-monitor"
  ro="$(kpruntime rollout --name "$monitor" --wait-s 240 2>/dev/null | tr -d '\r')" || ro=""
  rid="$(printf '%s' "$ro" | kp_py "$KP_JSON_PY" get - id "" | tr -d '\r')"
  case "$rid" in r_*) ;; *) die "core did not take up RolloutMonitor $monitor within 240 s ($ro)" ;; esac
  log "RolloutMonitor $monitor watched as rollout $rid"
  from="$(kc get node "$node" -o jsonpath='{.status.nodeInfo.kubeletVersion}' | tr -d '\r')"
  s1_static_images >"$run_dir/artifacts/s1-static-pods-before.txt"
  kp_py "$KP_JSON_PY" object --pretty "monitor=$monitor" "rollout_id=$rid" "node=$node" \
    "from=$from" "to=$S1_K8S_TO" "window_s:=$window" >"$run_dir/artifacts/s1-live-setup.json"
  kp_kubepulse_images "$run_dir/artifacts/kubepulse-images.tsv"
}

# s1_live_collect PHASE OUT NODE: the live variant's evidence, the watcher (pre) and the
# ground-truth check (post). Returns 1 when the watcher or the check could not run.
s1_live_collect() {
  local phase="$1" out="$2" node="$3" monitor n rc=0
  monitor="$(s1_monitor)"
  s1_static_images >"$out/static-pods.txt" 2>>"$out/errors.txt" || note "static pods failed"
  kc get rolloutmonitors.kubepulse.example.io -o yaml >"$out/rolloutmonitors.yaml" 2>>"$out/errors.txt" || note "get rolloutmonitors failed"
  kc -n "$KP_AGENT_NAMESPACE" get pods -o wide >"$out/kubepulse-agent-pods.txt" 2>>"$out/errors.txt" || note "get agent pods failed"
  for n in $(kind_nodes); do
    kp_node_exec "$n" curl -s --max-time 5 "http://127.0.0.1:9469/metrics" 2>/dev/null |
      grep -E '^kubepulse_probe_(success_ratio|failures_total)' >"$out/agent-probes-$n.txt" || note "agent metrics on $n failed"
  done
  kpcore metrics >"$out/core-metrics.json" 2>>"$out/errors.txt" || note "core metrics failed"
  [ -n "${KP_RUN_DIR:-}" ] && [ -n "${KP_MODE:-}" ] || return 0
  case "$phase" in
    pre)
      kpruntime_watch_start "$KP_MODE" $((ACTION_WAIT_S + IMPACT_TIMEOUT_S + POST_IMPACT_OBSERVE_S + DETECT_WINDOW_S + 600)) \
        --expect-modes step --expect-features probe_cross_node_success || {
        note "runtime watcher did not start"
        rc=1
      }
      ;;
    post)
      kpruntime check --run-dir "$(kp_native_path "$KP_RUN_DIR")" --scenario S1 --mode "$KP_MODE" --window-s "$DETECT_WINDOW_S" \
        --node "$node" --rollout-name "${monitor:-unknown}" --feature probe_cross_node_success \
        >"$out/ground-truth-check.out" 2>"$out/ground-truth-check.log" || {
        note "ground-truth check failed (see ground-truth-check.log)"
        rc=1
      }
      log "ground truth: $(tr -d '\r' <"$out/ground-truth-check.out" 2>/dev/null)"
      ;;
  esac
  return "$rc"
}
