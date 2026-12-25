#!/usr/bin/env bash
# testbed/vm/upgrade.sh [--scenario DIR] [--run-id ID | --run-dir DIR] [--steps-only]
# The official kubeadm upgrade flow K8S_FROM -> K8S_TO on the Tier 2 cluster. UNTESTED against
# real VMs. DIR defaults to scenarios/S1-reddit-rr (the S1 equivalence validation); K8S_FROM and
# K8S_TO come from DIR/scenario.env when it sets them, else from vm.env (1.23.17 -> 1.24.17).
#
# Standalone (the default) it writes a complete run directory results/tier2/<slug>/<run-id>/:
# manifest.json, events.jsonl (step_start and step_end around every step; the scenario's evidence
# hook may add impact), evidence/<NN>-<step>-<node>-nodes.tsv after every step (node versions,
# Ready, labels and taints) plus whatever DIR/lib-t2.sh's t2_evidence hook records (S1: BIRD routes
# and the cross-node probe), kubeadm-upgrade-plan.txt, logs/steps.log, snapshot-pre/ and
# snapshot-post/ (with node facts over SSH, testbed/vm/nodefacts.sh).
#
# With --steps-only (scenarios/run-t2.sh) it performs only the steps and writes the step events,
# the per-step evidence, kubeadm-upgrade-plan.txt and logs into --run-dir; the runner owns the
# manifest, the snapshots and the impact detection.
#
# Steps (upgrade-replay skill; step kinds from docs/specs/data-formats.md section 5):
#   control plane: cp_upgrade (kubeadm binary, `kubeadm upgrade plan`, `kubeadm upgrade apply`),
#   node_drain, node_upgrade (kubelet and kubectl, restart), node_uncordon.
#   each worker: node_drain, node_upgrade (kubeadm binary, `kubeadm upgrade node`, kubelet and
#   kubectl, restart), node_uncordon.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-upgrade'
RUN_ID=""
RUN_DIR=""
STEPS_ONLY=false
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)
      [ $# -ge 2 ] || die "--scenario needs a directory"
      t2_use_scenario "$2"
      shift
      ;;
    --run-id)
      [ $# -ge 2 ] || die "--run-id needs a value"
      RUN_ID="$2"
      shift
      ;;
    --run-dir)
      [ $# -ge 2 ] || die "--run-dir needs a directory"
      RUN_DIR="$2"
      shift
      ;;
    --steps-only) STEPS_ONLY=true ;;
    *) die "usage: upgrade.sh [--scenario DIR] [--run-id ID | --run-dir DIR] [--steps-only]" ;;
  esac
  shift
done
[ -n "${T2_SCENARIO_DIR:-}" ] || t2_use_scenario "$KP_ROOT/scenarios/S1-reddit-rr"
load_vm_env
SLUG="$(basename "$T2_SCENARIO_DIR")"
# T2_KUBEADM_UPGRADE_NODE_ARGS: extra arguments for each worker's `kubeadm upgrade node`, set only by
# a scenario variant (S13_IGNORE_PREFLIGHT=1: --ignore-preflight-errors=SystemVerification); the run
# manifest records it. It goes into a remote shell command, so only letters, digits, spaces and
# = , . _ - are accepted.
KUBEADM_NODE_ARGS="${T2_KUBEADM_UPGRADE_NODE_ARGS:-}"
case "$KUBEADM_NODE_ARGS" in
  *[!A-Za-z0-9=,._\ -]*) die "T2_KUBEADM_UPGRADE_NODE_ARGS may hold only letters, digits, spaces and = , . _ -" ;;
esac
t2_require_provider_tools
require_cmd kubectl
require_sandbox_context "$T2_CONTEXT"
if [ -f "$T2_SCENARIO_DIR/lib-t2.sh" ]; then
  # shellcheck source=/dev/null
  . "$T2_SCENARIO_DIR/lib-t2.sh"
fi

if [ -n "$RUN_DIR" ]; then
  mkdir -p "$RUN_DIR"
  RUN_DIR="$(kp_abspath "$RUN_DIR")"
else
  [ "$STEPS_ONLY" = false ] || die "--steps-only needs --run-dir"
  [ -n "$RUN_ID" ] || RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-upgrade"
  case "$RUN_ID" in *[!A-Za-z0-9._-]* | .*) die "invalid run id '$RUN_ID'" ;; esac
  RUN_DIR="$KP_ROOT/results/tier2/$SLUG/$RUN_ID"
  [ ! -e "$RUN_DIR" ] || die "run directory exists: $RUN_DIR"
fi
mkdir -p "$RUN_DIR/evidence" "$RUN_DIR/logs" "$RUN_DIR/artifacts"
EVENTS="$RUN_DIR/events.jsonl"
# shellcheck disable=SC2034 # used by the scenario hook t2_evidence (S1 lib-t2.sh)
VERIFY="$RUN_DIR/verify.jsonl"
export T2_STEPS_ONLY="$STEPS_ONLY"
log "Tier 2 upgrade $K8S_FROM -> $K8S_TO on $T2_CONTEXT ($T2_PROVIDER, $SLUG); artifacts in $RUN_DIR"

if [ "$STEPS_ONLY" = false ]; then
  # One KEY=VALUE argument per line of t2_manifest_args (bash 3.2: no arrays by reference).
  set --
  while IFS= read -r kv; do
    [ -n "$kv" ] && set -- "$@" "$kv"
  done <<EOF
$(t2_manifest_args)
EOF
  write_manifest "$RUN_DIR/manifest.json" "scenario=${SCENARIO_ID:-$SLUG}" "mode=tier2-upgrade" "run_id=$RUN_ID" \
    "$@" "seed:=null" "teardown_file=${T2_TEARDOWN_FILE:-}"
fi

snapshot() { # dir
  t2_snapshot "$RUN_DIR/$1" "$RUN_DIR/artifacts/nodefacts-${1#snapshot-}.jsonl" >"$RUN_DIR/logs/$1.log" 2>&1 ||
    warn "$1 failed (logs/$1.log)"
}

# evidence LABEL: node versions, Ready, labels and taints after a step, then the scenario's hook.
evidence() {
  local label="$1"
  t2_kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.nodeInfo.kubeletVersion}{"\t"}{.status.conditions[?(@.type=="Ready")].status}{"\t"}{.spec.unschedulable}{"\t"}{.metadata.labels}{"\t"}{.spec.taints}{"\n"}{end}' \
    >"$RUN_DIR/evidence/$label-nodes.tsv" 2>&1 || true
  if command -v t2_evidence >/dev/null 2>&1; then
    t2_evidence "$label" || warn "evidence hook failed after $label"
  fi
}

STEP_N=1
step() { # kind node cmd...
  local kind="$1" node="$2" rc
  shift 2
  emit_event "$EVENTS" step_start "step=$kind" "node=$node" "index:=$STEP_N" "from=$K8S_FROM" "to=$K8S_TO"
  log "step $STEP_N: $kind $node"
  if "$@" >>"$RUN_DIR/logs/steps.log" 2>&1; then rc=0; else rc=$?; fi
  emit_event "$EVENTS" step_end "step=$kind" "node=$node" "index:=$STEP_N" "exit_code:=$rc"
  evidence "$(printf '%02d' "$STEP_N")-$kind-$node"
  STEP_N=$((STEP_N + 1))
  [ "$rc" -eq 0 ] || die "step $kind on $node failed (exit $rc; logs/steps.log). Teardown: $(t2_teardown_cmd)"
}

# Step bodies run inside `if` (in step), where set -e does not apply: chain with || return.
cp_upgrade() {
  vm_prep "$VM_CP" binaries "$K8S_TO" kubeadm || return
  vm_sh "$VM_CP" 'kubeadm upgrade plan' >"$RUN_DIR/kubeadm-upgrade-plan.txt" 2>&1 || warn "kubeadm upgrade plan failed (see kubeadm-upgrade-plan.txt)"
  vm_sh "$VM_CP" "kubeadm upgrade apply -y $K8S_TO" || return
  api_ready
}
# The API server restarts during `kubeadm upgrade apply` and again when the control plane's kubelet
# restarts its static pods; the first Azure run (2026-12-24, S9 fault-1) failed its uncordon right
# then with "connection forcibly closed". Wait for /readyz before the next API call, and retry the
# idempotent kubectl steps on transient errors.
api_ready_once() { t2_kc get --raw=/readyz >/dev/null 2>&1; }
api_ready() {
  wait_until 180 5 api_ready_once || { warn "API server not ready after 180s"; return 1; }
}
kc_retry() { # cmd... : up to 6 attempts, 10 s apart, for idempotent kubectl calls
  local i=1
  while :; do
    "$@" && return 0
    [ "$i" -ge 6 ] && return 1
    warn "attempt $i of 6 failed: $*; retrying in 10s"
    i=$((i + 1))
    sleep 10
    api_ready || true
  done
}
drain() { kc_retry t2_kc drain "$1" --ignore-daemonsets --delete-emptydir-data --timeout=300s; }
uncordon() { kc_retry t2_kc uncordon "$1"; }
kubelet_upgrade() { # vm
  vm_prep "$1" binaries "$K8S_TO" kubelet kubectl || return
  vm_sh "$1" 'systemctl daemon-reload && systemctl restart kubelet' || return
}
cp_kubelet_upgrade() { # vm: the control plane's kubelet restarts the API server's static pod
  kubelet_upgrade "$1" || return
  api_ready
}
worker_upgrade() { # vm
  vm_prep "$1" binaries "$K8S_TO" kubeadm || return
  vm_sh "$1" "kubeadm upgrade node${KUBEADM_NODE_ARGS:+ $KUBEADM_NODE_ARGS}" || return
  kubelet_upgrade "$1" || return
}

[ "$STEPS_ONLY" = true ] || snapshot snapshot-pre
evidence "00-before"
step cp_upgrade "$VM_CP" cp_upgrade
step node_drain "$VM_CP" drain "$VM_CP"
step node_upgrade "$VM_CP" cp_kubelet_upgrade "$VM_CP"
step node_uncordon "$VM_CP" uncordon "$VM_CP"
for vm in $VM_WORKERS; do
  step node_drain "$vm" drain "$vm"
  step node_upgrade "$vm" worker_upgrade "$vm"
  step node_uncordon "$vm" uncordon "$vm"
done
if [ "$STEPS_ONLY" = false ]; then
  if ! grep -q '"event": *"impact"' "$EVENTS" 2>/dev/null; then emit_event "$EVENTS" no_impact "after=all-steps"; fi
  snapshot snapshot-post
fi
log "done: ${RUN_DIR#"$KP_ROOT"/}"
log "Teardown when finished: $(t2_teardown_cmd)"
