#!/usr/bin/env bash
# S1 rollout steps (live variant only, S1_LIVE=1): a real `kubeadm upgrade apply` patch upgrade of
# the control plane inside its kind node container. The runner starts this script first and starts
# the label action at the event cp_upgraded (ACTION_ON_EVENT), when kubeadm has replaced the static
# pods and the API server answers again: kubeadm 1.24 removes the master label at that point of
# `upgrade apply` (cmd/kubeadm/app/cmd/upgrade/apply.go, v1.24.17, runApply). The step ends after
# the action. The default variant has no rollout: nothing to do.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-steps
[ "$S1_LIVE" = 1 ] || exit 0
EVENTS="${1:-}"
[ -n "$EVENTS" ] || die "usage: steps.sh <events.jsonl>"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/S1-reddit-rr/lib-live.sh
. "$SCENARIO_DIR/lib-live.sh"

NODE="$(s1_cp_node)"
MONITOR="$(s1_monitor)"
OUT="$(kp_run_dir)/artifacts"
mkdir -p "$OUT"
cp_step() { emit_event "$EVENTS" "$1" "step=cp_upgrade" "node=$NODE" "rollout_monitor=$MONITOR" "to=$S1_K8S_TO" "${@:2}"; }
fail() {
  cp_step step_end "exit_code:=1"
  die "$1"
}
api_ready() { kc get --raw=/readyz >/dev/null 2>&1 && kc get nodes >/dev/null 2>&1; }
upgraded() { [ "$(s1_static_images | grep -E '^kube-(apiserver|controller-manager|scheduler)=' | grep -c ":$S1_K8S_TO\$")" = 3 ]; }

cp_step step_start
# kind creates its clusters without kubeadm's preflight checks (they cannot pass in a node
# container), so the upgrade ignores them too.
log "kubeadm upgrade apply $S1_K8S_TO on $NODE"
kp_node_exec "$NODE" "$S1_NODE_STATE_DIR/kubeadm" upgrade apply -y "$S1_K8S_TO" --ignore-preflight-errors=all \
  >"$OUT/kubeadm-upgrade-apply.txt" 2>&1 || fail "kubeadm upgrade apply failed (artifacts/kubeadm-upgrade-apply.txt)"
wait_until 180 2 api_ready || fail "the API server is not ready 180 s after kubeadm finished"
wait_until 120 2 upgraded || fail "the control-plane static pods do not all run $S1_K8S_TO"
s1_static_images >"$OUT/s1-static-pods-after.txt"
cp_step cp_upgraded
acted() { grep -q '"event":[[:space:]]*"inject"' "$EVENTS"; }
wait_until 120 1 acted || fail "the runner's action did not follow cp_upgraded"
cp_step step_end "exit_code:=0"
