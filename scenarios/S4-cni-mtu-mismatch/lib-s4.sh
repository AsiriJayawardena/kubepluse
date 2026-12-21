# shellcheck shell=bash
# S4 helpers, sourced by the S4 scripts after scenario.env. Sourced, never run: they act on a
# cluster only through the functions their callers pass in, KFN (context-pinned kubectl, `kc`) and
# XFN (docker exec into a checked node container, `kp_node_exec`).

# s4_iface CNI OVERRIDE: the interface the other nodes' pod traffic enters a node on.
s4_iface() {
  if [ -n "${2:-}" ]; then
    printf '%s\n' "$2"
    return 0
  fi
  case "$1" in
    calico) printf 'tunl0\n' ;; # Calico IPIP: the rule sees the inner packet after decapsulation
    *) printf 'eth0\n' ;;       # kindnet: plain routing over the kind network
  esac
}

# s4_probe_ips KFN NODE: the pod IPs of the probe pods on NODE (the KubePulse canary and s4-probe),
# one per line: the pods whose inbound path the fault (or the control) changes.
s4_probe_ips() {
  local kfn="$1" node="$2"
  {
    "$kfn" -n "$S4_CANARY_NAMESPACE" get pods -l "$S4_CANARY_SELECTOR" --field-selector "spec.nodeName=$node,status.phase=Running" \
      -o jsonpath='{range .items[*]}{.status.podIP}{"\n"}{end}'
    "$kfn" -n "$S4_NAMESPACE" get pods -l "$S4_PROBE_SELECTOR" --field-selector "spec.nodeName=$node,status.phase=Running" \
      -o jsonpath='{range .items[*]}{.status.podIP}{"\n"}{end}'
  } | tr -d '\r' | grep -E '^[0-9a-fA-F.:]+$' | sort -u
}

# s4_rules_add XFN NODE IFACE MTU TARGET IP...: insert one raw-table PREROUTING rule per IP that
# matches packets entering on IFACE for that pod and longer than MTU bytes. TARGET DROP drops them
# (the fault); an empty TARGET only counts them (the control).
s4_rules_add() {
  local xfn="$1" node="$2" iface="$3" mtu="$4" target="$5"
  shift 5
  [ $# -gt 0 ] || return 1
  # shellcheck disable=SC2016 # expanded by the node's shell
  "$xfn" "$node" sh -c '
    iface=$1 len=$(($2 + 1)) comment=$3 target=$4
    shift 4
    for ip in "$@"; do
      if [ -n "$target" ]; then
        iptables -t raw -I PREROUTING 1 -i "$iface" -d "$ip/32" -m length --length "$len:65535" -m comment --comment "$comment" -j "$target" || exit 1
      else
        iptables -t raw -I PREROUTING 1 -i "$iface" -d "$ip/32" -m length --length "$len:65535" -m comment --comment "$comment" || exit 1
      fi
    done' s4-rules "$iface" "$mtu" "$S4_RULE_COMMENT" "$target" "$@"
}

# s4_rules_remove XFN NODE: delete every rule carrying the S4 comment (idempotent).
s4_rules_remove() {
  local xfn="$1" node="$2"
  # shellcheck disable=SC2016 # expanded by the node's shell
  "$xfn" "$node" sh -c '
    iptables -t raw -S PREROUTING | grep -e "--comment $1" | sed "s/^-A /-D /" | while read -r rule; do
      iptables -t raw $rule || exit 1
    done' s4-rules "$S4_RULE_COMMENT"
}

# s4_rules_dump XFN NODE: the raw PREROUTING chain with exact counters.
s4_rules_dump() {
  "$1" "$2" iptables -t raw -L PREROUTING -v -n -x
}

# s4_kubelet_version KFN NODE: the kubelet version the node reports.
s4_kubelet_version() {
  "$1" get node "$2" -o jsonpath='{.status.nodeInfo.kubeletVersion}' 2>/dev/null | tr -d '\r'
}

# s4_node_ready KFN NODE: 0 when the node's Ready condition is True.
s4_node_ready() {
  [ "$("$1" get node "$2" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null | tr -d '\r')" = True ]
}

# s4_kubelet_restore KFN XFN NODE TIMEOUT_S: when the node holds a saved original kubelet
# ($S4_NODE_STATE_DIR/kubelet.orig), put it back, restart the kubelet and wait until the node is
# Ready on the saved version. A no-op (0) when nothing was saved.
s4_kubelet_restore() {
  local kfn="$1" xfn="$2" node="$3" timeout="$4" want i
  "$xfn" "$node" test -f "$S4_NODE_STATE_DIR/kubelet.orig" || return 0
  want="$("$xfn" "$node" cat "$S4_NODE_STATE_DIR/version.orig" 2>/dev/null | tr -d '\r\n')"
  # shellcheck disable=SC2016 # expanded by the node's shell
  "$xfn" "$node" sh -c '
    set -e
    k="$(command -v kubelet)"
    cp -p "$1/kubelet.orig" "$k.kp-s4"
    mv -f "$k.kp-s4" "$k"
    systemctl restart kubelet
    rm -f "$1/kubelet.orig" "$1/kubelet.new"' s4-restore "$S4_NODE_STATE_DIR" || return 1
  i=0
  while [ "$i" -lt "$timeout" ]; do
    if s4_node_ready "$kfn" "$node" && { [ -z "$want" ] || [ "$(s4_kubelet_version "$kfn" "$node")" = "$want" ]; }; then
      "$xfn" "$node" rm -f "$S4_NODE_STATE_DIR/version.orig"
      return 0
    fi
    sleep 5
    i=$((i + 5))
  done
  return 1
}
