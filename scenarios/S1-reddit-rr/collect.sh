#!/usr/bin/env bash
# S1 evidence into the directory given as $1 (the runner calls it before the action, into
# artifacts/pre, and after it, into artifacts/post). Best effort: a failed item is noted
# in errors.txt and never fails the run. The live variant adds its own evidence, the runtime watcher
# (pre) and the ground-truth check (post), and fails when one of those two could not run.
#   bird-routes.json            {"ts", "nodes": {"<node>": {"bird_routes": N}}}
#   bird-routes-<node>.txt      `ip route show proto bird` inside each kind node container
#   bgp-protocols-<node>.txt    birdcl `show protocols` from each calico-node pod
#   node-labels.txt, calico-*.yaml
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-collect
load_profile "$PROFILE"
require_sandbox_context "$KCTX"

[ $# -eq 1 ] || die "usage: collect.sh <output-dir>"
OUT="$1"
mkdir -p "$OUT"
note() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >>"$OUT/errors.txt"; }

# BIRD routes per node, via docker exec into the kind node containers (node network
# namespace; independent of the pod network the fault breaks).
pairs=""
for n in $(kind_nodes); do
  if docker exec "$n" ip route show proto bird >"$OUT/bird-routes-$n.txt" 2>>"$OUT/errors.txt"; then
    c="$(tr -d '\r' <"$OUT/bird-routes-$n.txt" | grep -c .)"
    pairs="$pairs nodes.$n.bird_routes:=$c"
  else
    note "docker exec $n ip route failed"
    pairs="$pairs nodes.$n.bird_routes:=null"
  fi
done
# shellcheck disable=SC2086 # one KEY:=VALUE word per node; node names have no spaces
kp_py "$KP_JSON_PY" object --pretty --ts "metric=bird_routes_per_node" $pairs >"$OUT/bird-routes.json" ||
  note "cannot write bird-routes.json"

# BGP sessions as BIRD sees them.
for p in $(kc -n calico-system get pods -l k8s-app=calico-node -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.spec.nodeName}{"\n"}{end}' 2>/dev/null | tr -d '\r'); do
  pod="${p%%|*}"
  node="${p#*|}"
  kc -n calico-system exec "$pod" -c calico-node -- birdcl -s /var/run/calico/bird.ctl show protocols \
    >"$OUT/bgp-protocols-$node.txt" 2>>"$OUT/errors.txt" || note "birdcl on $pod failed"
done

# Node labels and Calico BGP objects.
kc get nodes -L "$MASTER_LABEL,$CP_SELECTOR,$CONTROL_LABEL" >"$OUT/node-labels.txt" 2>>"$OUT/errors.txt" || note "kubectl get nodes failed"
kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.labels}{"\t"}{.spec.taints}{"\n"}{end}' \
  >"$OUT/node-labels-taints.tsv" 2>>"$OUT/errors.txt" || note "node labels/taints failed"
calicoctl_k get bgppeers -o yaml >"$OUT/calico-bgppeers.yaml" 2>>"$OUT/errors.txt" || note "calicoctl get bgppeers failed"
calicoctl_k get bgpconfigurations -o yaml >"$OUT/calico-bgpconfigurations.yaml" 2>>"$OUT/errors.txt" || note "calicoctl get bgpconfigurations failed"
calicoctl_k get nodes -o yaml >"$OUT/calico-nodes.yaml" 2>>"$OUT/errors.txt" || note "calicoctl get nodes failed"
rc=0
if [ "$S1_LIVE" = 1 ]; then
  # shellcheck source=scenarios/S1-reddit-rr/lib-live.sh
  . "$SCENARIO_DIR/lib-live.sh"
  s1_live_collect "$(basename "$OUT")" "$OUT" "$(s1_cp_node)" || rc=1
fi
[ -s "$OUT/errors.txt" ] || rm -f "$OUT/errors.txt"
log "evidence in $OUT"
exit "$rc"
