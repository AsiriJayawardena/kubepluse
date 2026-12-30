# shellcheck shell=bash
# experiments/e3/cases/lib/calico.sh: a Calico cluster whose routes come from route reflectors that a BGPPeer
# chooses by a selector, as in S1. Source it after lib/case.sh and lib/controlplane.sh.

# case_bgp_up: every calico-node has at least one established BGP session.
case_bgp_up() {
  local pods pod n
  pods="$(kc -n calico-system get pods -l k8s-app=calico-node -o name 2>/dev/null | tr -d '\r')" || return 1
  [ -n "$pods" ] || return 1
  for pod in $pods; do
    n="$(kc -n calico-system exec "$pod" -c calico-node -- birdcl -s /var/run/calico/bird.ctl show protocols 2>/dev/null | grep -c Established)" || n=0
    [ "${n:-0}" -ge 1 ] || return 1
  done
}

_case_calico_node() { calicoctl_k get node "$1" -o yaml 2>/dev/null | grep -q "$2"; }

# case_reflector NODE CLUSTER_ID: make a node a route reflector.
case_reflector() {
  wait_until 300 5 _case_calico_node "$1" ipv4Address || die "Calico node $1 has no BGP address after 300s"
  calicoctl_k patch node "$1" --patch "{\"spec\":{\"bgp\":{\"routeReflectorClusterID\":\"$2\"}}}"
  _case_calico_node "$1" "routeReflectorClusterID: $2" || die "$1 is no route reflector"
}

# case_bgp_sessions TMP_DIR: the established sessions as {"bgp_sessions": ["<node>><peer address>", ...]}, for a
# case's coverage.sh. A selector that matches no node takes them down before the upgrade even starts.
case_bgp_sessions() {
  local tmp="$1" pod node
  kc -n calico-system get pods -l k8s-app=calico-node \
    -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{"\n"}{end}' >"$tmp/raw" || return 2
  tr -d '\r' <"$tmp/raw" | grep . >"$tmp/pods" || return 2
  : >"$tmp/sessions"
  while read -r pod node; do
    kc -n calico-system exec "$pod" -c calico-node -- birdcl -s /var/run/calico/bird.ctl show protocols \
      >"$tmp/protocols" </dev/null || return 2
    # "Node_172_18_0_5 BGP master up 12:00:00 Established": the name ends with the peer's address.
    tr -d '\r' <"$tmp/protocols" | awk -v node="$node" '$2 == "BGP" && /Established/ {
      n = split($1, a, "_")
      if (n >= 4) printf "%s>%s.%s.%s.%s\n", node, a[n-3], a[n-2], a[n-1], a[n]
    }' >>"$tmp/sessions"
  done <"$tmp/pods"
  kp_py -c 'import json, sys; print(json.dumps({"bgp_sessions": sorted(set(sys.stdin.read().split()))}))' <"$tmp/sessions"
}
