#!/usr/bin/env bash
# S4 control (docs/specs/scenarios.md, S4: "set the same MTU on every node"): the same rule as the
# fault, on every node's probe pods, without a target. It matches and counts the same packets and
# drops none: the uniform state in which no node's path is smaller than its pods' MTU. Same objects
# and the same calls as inject.sh (one docker exec per node), no waiting.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S4-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/lib/kpruntime.sh
. "$KP_ROOT/scenarios/lib/kpruntime.sh"
# shellcheck source=scenarios/S4-cni-mtu-mismatch/lib-s4.sh
. "$SCENARIO_DIR/lib-s4.sh"

IFACE="$(s4_iface "$CNI" "$S4_INGRESS_IFACE")"
for n in $(kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | tr -d '\r'); do
  ips="$(s4_probe_ips kc "$n")"
  [ -n "$ips" ] || die "no probe pods on $n"
  log "counting (not dropping) packets over $S4_MTU bytes entering $IFACE for $(printf '%s' "$ips" | tr '\n' ' ')on $n"
  # shellcheck disable=SC2086 # one argument per pod IP
  s4_rules_add kp_node_exec "$n" "$IFACE" "$S4_MTU" "" $ips
done
