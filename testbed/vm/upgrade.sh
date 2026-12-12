#!/usr/bin/env bash
# testbed/vm/upgrade.sh [--run-id ID]: the official kubeadm upgrade flow K8S_FROM -> K8S_TO on
# the Tier 2 cluster, for the S1 equivalence validation. UNTESTED in Phase 0.
#
# Writes results/tier2/S1-reddit-rr/<run-id>/: manifest.json, events.jsonl (step_start and
# step_end around every step, impact when the S1 probe first drops below IMPACTED_BELOW),
# verify.jsonl, evidence/<n>-<step>-<node>.json (node labels and taints, BIRD routes per VM,
# probe ratio) after every step, kubeadm-upgrade-plan.txt, snapshot-pre/, snapshot-post/.
#
# Steps (upgrade-replay skill): control plane: cp_upgrade (kubeadm binary, `kubeadm upgrade
# plan`, `kubeadm upgrade apply`), node_drain, node_upgrade (kubelet and kubectl, restart),
# node_uncordon. Each worker: node_drain, node_upgrade (kubeadm binary, `kubeadm upgrade
# node`, kubelet and kubectl, restart), node_uncordon.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-upgrade'
load_vm_env
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$S1_DIR/scenario.env"
# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$S1_DIR/lib-probe.sh"
require_cmd multipass
require_cmd kubectl
require_sandbox_context "$T2_CONTEXT"

RUN_ID=""
if [ "${1:-}" = --run-id ] && [ -n "${2:-}" ]; then RUN_ID="$2"; fi
[ -n "$RUN_ID" ] || RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-upgrade"
case "$RUN_ID" in *[!A-Za-z0-9._-]* | .*) die "invalid run id '$RUN_ID'" ;; esac
RUN_DIR="$KP_ROOT/results/tier2/S1-reddit-rr/$RUN_ID"
[ ! -e "$RUN_DIR" ] || die "run directory exists: $RUN_DIR"
mkdir -p "$RUN_DIR/evidence" "$RUN_DIR/logs"
EVENTS="$RUN_DIR/events.jsonl"
VERIFY="$RUN_DIR/verify.jsonl"
log "Tier 2 upgrade $K8S_FROM -> $K8S_TO on $T2_CONTEXT; artifacts in $RUN_DIR"

write_manifest "$RUN_DIR/manifest.json" "scenario=$SCENARIO_ID" "mode=tier2-upgrade" "run_id=$RUN_ID" \
  "profile=tier2-multipass" "cluster=$T2_PREFIX" "context=$T2_CONTEXT" "kind_version:=null" \
  "node_image=ubuntu:$T2_UBUNTU (multipass)" "cni=calico" "cni_version=calico $CALICO_VERSION" \
  "versions.from=$K8S_FROM" "versions.to=$K8S_TO" "images.probe=$PROBE_IMAGE" "pod_cidr=$T2_POD_CIDR" \
  "tool_versions.multipass=$(multipass version 2>/dev/null | tr -d '\r' | head -n 1)" "seed:=null"

snapshot() { # dir
  if [ -f "$KP_ROOT/testbed/snapshot.py" ]; then
    KUBECONFIG="$T2_KUBECONFIG" "$KP_PY" "$KP_ROOT/testbed/snapshot.py" --context "$T2_CONTEXT" --out "$RUN_DIR/$1" \
      >"$RUN_DIR/logs/$1.log" 2>&1 || warn "$1 failed (logs/$1.log)"
  else
    warn "testbed/snapshot.py missing; no $1"
  fi
}

IMPACTED=false
# evidence LABEL: labels, taints, BIRD routes and the S1 probe after a step.
evidence() {
  local label="$1" tmp ratio state pairs vm line
  pairs=""
  for vm in $(vm_all); do pairs="$pairs vms.$vm.bird_routes:=$(t2_bird_routes "$vm")"; done
  t2_kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.nodeInfo.kubeletVersion}{"\t"}{.metadata.labels}{"\t"}{.spec.taints}{"\n"}{end}' \
    >"$RUN_DIR/evidence/$label-nodes.tsv" 2>&1 || true
  master_nodes="$(t2_kc get nodes -l "$MASTER_LABEL" -o jsonpath='{range .items[*]}{.metadata.name}{" "}{end}' 2>/dev/null | tr -d '\r')" || master_nodes="?"
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/kp-t2-probe.XXXXXX")"
  s1_probe t2_kc "$PROBE_NAMESPACE" "$PROBE_SELECTOR" "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" "$tmp"
  rm -rf "$tmp"
  if [ -n "$S1P_ERROR" ]; then
    line="$(kp_py "$KP_JSON_PY" object --ts "metric=cross_node_http_success_ratio" "value:=null" "state=error" "error=$S1P_ERROR" "after=$label")"
    ratio=null
    state=error
  else
    ratio="$(s1_ratio "$S1P_OK" "$S1P_TOTAL")"
    state="$(ratio_state "$ratio" "$HEALTHY_MIN" "$IMPACTED_BELOW")"
    line="$(kp_py "$KP_JSON_PY" object --ts "metric=cross_node_http_success_ratio" "value:=$ratio" "state=$state" \
      "ok:=$S1P_OK" "total:=$S1P_TOTAL" "failed_pairs:=[$S1P_FAILED]" "after=$label")"
  fi
  printf '%s\n' "$line" >>"$VERIFY"
  # shellcheck disable=SC2086 # one KEY:=VALUE word per VM
  kp_py "$KP_JSON_PY" object --pretty --ts "after=$label" "nodes_with_master_label=$master_nodes" \
    "probe.value:=$ratio" "probe.state=$state" $pairs >"$RUN_DIR/evidence/$label.json"
  log "after $label: master label on [${master_nodes% }], probe $state ($ratio)"
  if [ "$state" = impacted ] && [ "$IMPACTED" = false ]; then
    IMPACTED=true
    emit_event "$EVENTS" impact "metric=cross_node_http_success_ratio" "value:=$ratio" "after=$label"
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
  [ "$rc" -eq 0 ] || die "step $kind on $node failed (exit $rc; logs/steps.log). Teardown: bash testbed/vm/down.sh"
}

# Step bodies run inside `if` (in step), where set -e does not apply: chain with || return.
cp_upgrade() {
  vm_prep "$VM_CP" binaries "$K8S_TO" kubeadm || return
  vm_sh "$VM_CP" 'kubeadm upgrade plan' >"$RUN_DIR/kubeadm-upgrade-plan.txt" 2>&1 || warn "kubeadm upgrade plan failed (see kubeadm-upgrade-plan.txt)"
  vm_sh "$VM_CP" "kubeadm upgrade apply -y $K8S_TO" || return
}
drain() { t2_kc drain "$1" --ignore-daemonsets --delete-emptydir-data --timeout=300s; }
kubelet_upgrade() { # vm
  vm_prep "$1" binaries "$K8S_TO" kubelet kubectl || return
  vm_sh "$1" 'systemctl daemon-reload && systemctl restart kubelet' || return
}
worker_upgrade() { # vm
  vm_prep "$1" binaries "$K8S_TO" kubeadm || return
  vm_sh "$1" 'kubeadm upgrade node' || return
  kubelet_upgrade "$1" || return
}

snapshot snapshot-pre
evidence "00-before"
step cp_upgrade "$VM_CP" cp_upgrade
step node_drain "$VM_CP" drain "$VM_CP"
step node_upgrade "$VM_CP" kubelet_upgrade "$VM_CP"
step node_uncordon "$VM_CP" t2_kc uncordon "$VM_CP"
for vm in $VM_WORKERS; do
  step node_drain "$vm" drain "$vm"
  step node_upgrade "$vm" worker_upgrade "$vm"
  step node_uncordon "$vm" t2_kc uncordon "$vm"
done
if [ "$IMPACTED" = false ]; then emit_event "$EVENTS" no_impact "after=all-steps"; fi
snapshot snapshot-post
log "done: ${RUN_DIR#"$KP_ROOT"/}. Expected for S1: master label gone after cp_upgrade, BIRD routes 0, probe impacted."
log "Teardown when finished: bash testbed/vm/down.sh"
