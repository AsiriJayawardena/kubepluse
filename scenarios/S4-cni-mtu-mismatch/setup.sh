#!/usr/bin/env bash
# S4 setup (docs/specs/scenarios.md, S4): testbed, KubePulse ready, the s4-probe DaemonSet, then a
# rollout with one upgraded node: a RolloutMonitor, and on <cluster>-worker2 a cordon, a kubelet
# patch upgrade (the pinned v1.31.4 binary swapped in, kubelet restarted) and an uncordon, each
# emitted as step_start/step_end events. Then it waits until the node has settled past
# stepHorizonWindows, so only cohort mode can tie a detection on that node to the rollout.
#
# Idempotent: it first undoes what an interrupted S4 run left (rules, the swapped kubelet, a
# cordon, old S4 monitors). The rollout steps run here and not in steps.sh because the fault must
# come after the upgraded node has settled; the runner starts steps.sh together with the action.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-setup
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/lib-s4.sh
. "$SCENARIO_DIR/lib-s4.sh"
require_cmd docker
NODE="$CLUSTER_NAME-$S4_NODE_SUFFIX"
RUN_DIR="$(kp_run_dir)"
EVENTS="${KP_EVENTS:-$RUN_DIR/events.jsonl}"
STATE_DIR="$(kp_scn_cache_dir)"
mkdir -p "$RUN_DIR/artifacts" "$STATE_DIR"

created=false
kind_cluster_exists || created=true
bash "$KP_ROOT/testbed/up.sh" "$PROFILE"
if [ "$created" = true ]; then kp_mark_cluster_created; fi
kp_node_container_check "$NODE"
kp_ensure_kubepulse "$created"
kpcore_token_note

# ------------------------------------------------------------------ leftovers of an interrupted run
for n in $(kind_nodes); do
  s4_rules_remove kp_node_exec "$n" || die "cannot remove old S4 rules on $n"
done
s4_kubelet_restore kc kp_node_exec "$NODE" "$SETUP_TIMEOUT_S" || die "cannot restore the original kubelet on $NODE"
if [ "$(kc get node "$NODE" -o jsonpath='{.spec.unschedulable}' | tr -d '\r')" = true ]; then
  log "$NODE is cordoned (an interrupted run?); uncordoning it"
  kc uncordon "$NODE"
fi
kc delete rolloutmonitors.kubepulse.example.io -l "$S4_MONITOR_LABEL" --ignore-not-found --wait=true

# ------------------------------------------------------------------ preconditions
active="$(kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - metrics.rollouts_active "" | tr -d '\r')"
case "$active" in
  0 | 0.0) ;;
  '') die "cannot read core's kubepulse_core_rollouts_active" ;;
  *) die "core is already watching a rollout (kubepulse_core_rollouts_active=$active); S4 needs its own. End that rollout first" ;;
esac
store="$(kpcore metrics 2>/dev/null | kp_py "$KP_JSON_PY" get - metrics.metrics_store_up "" | tr -d '\r')"
case "$store" in 1 | 1.0) ;; *) die "core's metrics store is not up (kubepulse_core_metrics_store_up=$store): detectors cannot score" ;; esac
versions="$(kc get nodes -o jsonpath='{range .items[*]}{.status.nodeInfo.kubeletVersion}{"\n"}{end}' | tr -d '\r' | sort -u)"
[ "$(printf '%s\n' "$versions" | grep -c .)" -eq 1 ] || die "the nodes run different kubelet versions ($(printf '%s' "$versions" | tr '\n' ' ')); S4 starts from one version"
ORIG_VERSION="$(s4_kubelet_version kc "$NODE")"
[ "$ORIG_VERSION" != "$S4_KUBELET_VERSION" ] || die "$NODE already runs $S4_KUBELET_VERSION"

kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests/s4-probe.yaml")"
kc -n "$S4_NAMESPACE" rollout status daemonset/s4-probe --timeout="${SETUP_TIMEOUT_S}s"
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >/dev/null 2>&1; }
wait_until "$SETUP_TIMEOUT_S" 10 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "the probes are not healthy before the rollout"
}

# ------------------------------------------------------------------ the pinned kubelet
arch="$(kp_node_exec "$NODE" uname -m | tr -d '\r')"
case "$arch" in
  x86_64 | amd64) arch=amd64 want_sha="$S4_KUBELET_SHA256_AMD64" ;;
  aarch64 | arm64) arch=arm64 want_sha="$S4_KUBELET_SHA256_ARM64" ;;
  *) die "unsupported node architecture $arch" ;;
esac
BIN="$KP_ROOT/.cache/kubelet/$S4_KUBELET_VERSION/linux-$arch/kubelet"
if [ ! -f "$BIN" ] || [ "$(kp_sha256 "$BIN")" != "$want_sha" ]; then
  mkdir -p "$(dirname "$BIN")"
  url="https://dl.k8s.io/release/$S4_KUBELET_VERSION/bin/linux/$arch/kubelet"
  log "downloading $url"
  kp_curl -o "$BIN.part" "$url" || die "download of $url failed"
  got="$(kp_sha256 "$BIN.part")"
  if [ "$got" != "$want_sha" ]; then
    rm -f "$BIN.part"
    die "kubelet $S4_KUBELET_VERSION ($arch): sha256 $got, pinned $want_sha"
  fi
  mv -f "$BIN.part" "$BIN"
fi
log "kubelet $S4_KUBELET_VERSION linux/$arch verified (sha256 $want_sha)"

# Cohort mode takes each node's reference from the preWindows windows before the rollout starts
# (data-formats section 5: at least 5 points, else the node has no reference). A fresh install, or
# a testbed that was suspended (the store then has a gap), lacks that history: wait until every
# node has a full reference period of the large-payload probe (2 missing windows tolerated).
# Observed 2026-12-22 (token-fault-1): the testbed resumed at 09:38, the rollout started at 09:42
# with 4 reference points per node, and cohort mode stayed silent.
WINDOW_S="$(kp_runtime_setting windowSeconds)"
PRE_WINDOWS="$(kp_runtime_setting rollout.preWindows)"
case "$WINDOW_S$PRE_WINDOWS" in '' | *[!0-9]*) WINDOW_S=60 PRE_WINDOWS=30 ;; esac
need=$((PRE_WINDOWS - 2))
history_ok() {
  local m
  m="$(kpruntime history --feature probe_success:large_payload --windows "$PRE_WINDOWS" --window-s "$WINDOW_S" 2>/dev/null |
    kp_py "$KP_JSON_PY" get - min "" | tr -d '\r')"
  case "$m" in '' | null | *[!0-9]*) return 1 ;; esac
  log "reference history: at least $m of $PRE_WINDOWS windows on every node (need $need)"
  [ "$m" -ge "$need" ]
}
if [ -n "${KUBEPULSE_DASHBOARD_TOKEN:-}" ]; then
  wait_until $(((PRE_WINDOWS + 5) * WINDOW_S)) "$WINDOW_S" history_ok ||
    die "fewer than $need windows of large-payload probe history on some node after waiting; cohort mode would have no reference"
elif [ "$created" = true ]; then
  log "fresh install, no token to check the history: waiting $((PRE_WINDOWS * WINDOW_S))s for a reference period"
  sleep $((PRE_WINDOWS * WINDOW_S))
else
  warn "no token: the reference history before the rollout cannot be checked (cohort mode needs $PRE_WINDOWS windows)"
fi

# ------------------------------------------------------------------ the rollout
base="$(basename "$RUN_DIR" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9-\n' '-' | sed 's/--*/-/g; s/^-//; s/-$//' | cut -c1-50)"
MONITOR="s4-${base:-$(date -u +%Y%m%dt%H%M%S)}"
MONITOR="${MONITOR%-}"
cat >"$RUN_DIR/artifacts/s4-rolloutmonitor.yaml" <<EOF
apiVersion: kubepulse.example.io/v1alpha1
kind: RolloutMonitor
metadata:
  name: $MONITOR
  labels:
    ${S4_MONITOR_LABEL%%=*}: ${S4_MONITOR_LABEL#*=}
    app.kubernetes.io/part-of: kubepulse-scenarios
spec:
  modes: [step, cohort, baseline]
EOF
kc create -f "$(kp_native_path "$RUN_DIR/artifacts/s4-rolloutmonitor.yaml")"
printf '%s\n' "$MONITOR" >"$STATE_DIR/s4-monitor"
ro="$(kpruntime rollout --name "$MONITOR" --wait-s 240 2>/dev/null | tr -d '\r')" || ro=""
ROLLOUT_ID="$(printf '%s' "$ro" | kp_py "$KP_JSON_PY" get - id "" | tr -d '\r')"
case "$ROLLOUT_ID" in r_*) ;; *) die "core did not take up RolloutMonitor $MONITOR within 240 s ($ro)" ;; esac
log "RolloutMonitor $MONITOR watched as rollout $ROLLOUT_ID"

step_start() { emit_event "$EVENTS" step_start "step=$1" "node=$NODE" "rollout_monitor=$MONITOR"; }
step_end() { emit_event "$EVENTS" step_end "step=$1" "node=$NODE" "rollout_monitor=$MONITOR" "exit_code:=$2"; }
on_version() { s4_node_ready kc "$NODE" && [ "$(s4_kubelet_version kc "$NODE")" = "$S4_KUBELET_VERSION" ]; }

step_start node_cordon
kc cordon "$NODE"
step_start node_upgrade
kp_node_exec "$NODE" mkdir -p "$S4_NODE_STATE_DIR"
# shellcheck disable=SC2016 # expanded by the node's shell
kp_node_exec "$NODE" sh -c '
  set -e
  if [ ! -f "$1/kubelet.orig" ]; then
    cp -p "$(command -v kubelet)" "$1/kubelet.orig"
    printf "%s\n" "$2" >"$1/version.orig"
  fi' s4-save "$S4_NODE_STATE_DIR" "$ORIG_VERSION"
kp_node_cp "$BIN" "$NODE" "$S4_NODE_STATE_DIR/kubelet.new"
# shellcheck disable=SC2016 # expanded by the node's shell
kp_node_exec "$NODE" sh -c '
  set -e
  k="$(command -v kubelet)"
  chmod 0755 "$1/kubelet.new"
  cp "$1/kubelet.new" "$k.kp-s4"
  mv -f "$k.kp-s4" "$k"
  systemctl restart kubelet' s4-upgrade "$S4_NODE_STATE_DIR"
rc=0
wait_until "$SETUP_TIMEOUT_S" 5 on_version || rc=1
step_end node_upgrade "$rc"
[ "$rc" -eq 0 ] || die "$NODE did not come back Ready on $S4_KUBELET_VERSION within ${SETUP_TIMEOUT_S}s (cleanup.sh restores the original kubelet)"
step_start node_uncordon
kc uncordon "$NODE"
step_end node_uncordon 0
step_end node_cordon 0
T_UNCORDON="$(utc_now)"
log "$NODE upgraded $ORIG_VERSION -> $S4_KUBELET_VERSION and uncordoned at $T_UNCORDON"

# ------------------------------------------------------------------ settle
horizon="$(kp_runtime_setting rollout.stepHorizonWindows)"
grace="$(kp_runtime_setting rollout.upgradeGraceSeconds)"
post="$(kp_runtime_setting rollout.cohortPostWindows)"
case "$horizon$grace$post" in '' | *[!0-9]*) horizon=15 grace=180 post=5 ;; esac
settle="$S4_SETTLE_S"
if [ -z "$settle" ]; then
  settle=$(((horizon + 1) * WINDOW_S))
  floor=$((grace + post * WINDOW_S))
  [ "$settle" -ge "$floor" ] || settle="$floor"
fi
log "settling ${settle}s after the uncordon (stepHorizonWindows $horizon x ${WINDOW_S}s + 1 window; cohort mode needs upgradeGraceSeconds $grace + $post windows)"
sleep "$settle"

ro="$(kpruntime rollout --name "$MONITOR" 2>/dev/null | tr -d '\r')" || ro=""
printf '%s\n' "$ro" >"$RUN_DIR/artifacts/s4-rollout-before.json"
IFS="$(printf '\t')" read -r phase upgraded pending action api_upgraded <<EOF
$(printf '%s' "$ro" | kp_py "$KP_JSON_PY" fields - phase cohorts.upgraded cohorts.pending recommendation.action api.cohorts.upgraded | tr -d '\r')
EOF
[ "$phase" = Watching ] || die "rollout $ROLLOUT_ID is $phase, not Watching"
[ "$upgraded" = 1 ] && [ "$pending" -ge 1 ] 2>/dev/null || die "RolloutMonitor $MONITOR cohorts: upgraded $upgraded, pending $pending (want 1 and at least 1)"
case "$api_upgraded" in
  null | '') log "cohort names need the token (status counts: upgraded $upgraded, pending $pending)" ;;
  *"\"$NODE\""*) log "upgraded cohort: $api_upgraded" ;;
  *) die "the upgraded cohort is $api_upgraded, not [$NODE]" ;;
esac
[ "$action" = continue ] || warn "the recommendation before the action is '$action', not continue (recorded in artifacts/s4-rollout-before.json)"
wait_until "$SETUP_TIMEOUT_S" 10 verify_healthy || {
  bash "$SCENARIO_DIR/verify.sh" || true
  die "the probes are not healthy after the rollout"
}
kp_py "$KP_JSON_PY" object --pretty "monitor=$MONITOR" "rollout_id=$ROLLOUT_ID" "node=$NODE" \
  "kubelet_from=$ORIG_VERSION" "kubelet_to=$S4_KUBELET_VERSION" "kubelet_sha256=$want_sha" "arch=$arch" \
  "t_uncordon=$T_UNCORDON" "settle_s:=$settle" "window_s:=$WINDOW_S" "step_horizon_windows:=$horizon" \
  >"$RUN_DIR/artifacts/s4-setup.json"
kp_kubepulse_images "$RUN_DIR/artifacts/kubepulse-images.tsv"
log "S4 precondition ready on $KCTX: rollout $ROLLOUT_ID, upgraded [$NODE], recommendation $action"
