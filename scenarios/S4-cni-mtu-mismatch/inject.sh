#!/usr/bin/env bash
# S4 fault (docs/specs/scenarios.md, S4): the upgraded node's pod network gets a path MTU of
# $S4_MTU with no ICMP "fragmentation needed": on <cluster>-worker2, packets longer than $S4_MTU
# bytes that enter the probe pods there (the KubePulse canary and s4-probe) from the other nodes
# are dropped. One state change (one docker exec inserting the rules), no waiting. The equivalence
# argument and its sources are in scenario.yaml (fault.equivalence).
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/lib-s4.sh
. "$SCENARIO_DIR/lib-s4.sh"

NODE="$CLUSTER_NAME-$S4_NODE_SUFFIX"
IFACE="$(s4_iface "$CNI" "$S4_INGRESS_IFACE")"
ips="$(s4_probe_ips kc "$NODE")"
[ "$(printf '%s\n' "$ips" | grep -c .)" -ge 2 ] || die "expected the canary and s4-probe pods on $NODE, found IPs: $ips"
log "dropping packets over $S4_MTU bytes entering $IFACE for $(printf '%s' "$ips" | tr '\n' ' ')on $NODE"
# shellcheck disable=SC2086 # one argument per pod IP
s4_rules_add kp_node_exec "$NODE" "$IFACE" "$S4_MTU" DROP $ips
