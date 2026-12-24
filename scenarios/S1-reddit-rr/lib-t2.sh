# shellcheck shell=bash
# S1 hooks for the Tier 2 recipe (testbed/vm/), the equivalence validation of S1's fault-equivalent
# injection on a real kubeadm 1.23 -> 1.24 upgrade. Sourced by testbed/vm/cluster-init.sh
# (t2_precondition) and testbed/vm/upgrade.sh (t2_evidence), never run. It acts only through t2_kc,
# t2_calicoctl and vm_sh from testbed/vm/lib-vm.sh, which pin the context and the VM names.
#
# S1 needs BGP in the data path (Calico BGP + IPIP), which the Azure fabric does not carry, so S1
# runs on local VMs only (T2_PROVIDER=multipass).

# shellcheck source=scenarios/S1-reddit-rr/lib-probe.sh
. "$S1_DIR/lib-probe.sh"

s1_t2_require_multipass() {
  [ "$T2_PROVIDER" = multipass ] ||
    die "S1 needs Calico BGP + IPIP, and Azure does not carry IP-in-IP (testbed/assets/calico/installation-vxlan.yaml); run the S1 validation on local VMs (T2_PROVIDER=multipass)"
}

s1_t2_probe_healthy() {
  local tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/kp-t2-probe.XXXXXX")"
  s1_probe t2_kc "$PROBE_NAMESPACE" "$PROBE_SELECTOR" "$PROBE_WGET_TIMEOUT_S" "$PROBE_HARD_TIMEOUT_S" "$tmp"
  rm -rf "$tmp"
  [ -z "$S1P_ERROR" ] && [ "$(ratio_state "$(s1_ratio "$S1P_OK" "$S1P_TOTAL")" "$HEALTHY_MIN" "$IMPACTED_BELOW")" = healthy ]
}

# t2_precondition: the S1 precondition (docs/specs/scenarios.md S1, setup steps 1-5).
t2_precondition() {
  s1_t2_require_multipass
  ensure_calicoctl "$CALICO_VERSION"
  log "S1 1/4: $MASTER_LABEL on control-plane nodes (kubeadm 1.23 sets it already)"
  t2_kc label nodes -l "$CP_SELECTOR" "$MASTER_LABEL=" --overwrite
  log "S1 2/4: routeReflectorClusterID $RR_CLUSTER_ID on $VM_CP"
  t2_calicoctl patch node "$VM_CP" --patch "{\"spec\":{\"bgp\":{\"routeReflectorClusterID\":\"$RR_CLUSTER_ID\"}}}"
  log "S1 3/4: BGPPeer, then mesh off"
  t2_calicoctl apply -f "$(kp_native_path "$S1_DIR/manifests/bgppeer.yaml")"
  sleep 15
  t2_calicoctl apply -f "$(kp_native_path "$S1_DIR/manifests/bgpconfiguration.yaml")"
  log "S1 4/4: probes"
  t2_kc apply -f "$(kp_native_path "$S1_DIR/manifests/probe.yaml")"
  t2_kc -n "$PROBE_NAMESPACE" rollout status ds/probe --timeout=300s
  wait_until 600 10 s1_t2_probe_healthy || die "S1 probes not healthy after 600s"
}

S1_T2_IMPACTED=false
# t2_evidence LABEL: BIRD routes per VM, nodes with the master label and the S1 probe after a step;
# in a standalone upgrade.sh run, the first impacted probe is also the run's impact event.
t2_evidence() {
  local label="$1" tmp ratio state pairs vm line master_nodes
  pairs=""
  for vm in $(vm_all); do pairs="$pairs vms.$vm.bird_routes:=$(t2_bird_routes "$vm")"; done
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
  if [ "$state" = impacted ] && [ "$S1_T2_IMPACTED" = false ] && [ "${T2_STEPS_ONLY:-false}" != true ]; then
    S1_T2_IMPACTED=true
    emit_event "$EVENTS" impact "metric=cross_node_http_success_ratio" "value:=$ratio" "after=$label"
  fi
}
