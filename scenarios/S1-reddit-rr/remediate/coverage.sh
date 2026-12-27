#!/usr/bin/env bash
# S1, what must not get smaller: the BGP sessions that are up, as "<node>><peer address>", read from BIRD in
# every calico-node pod. A selector that matches no node takes them all down before the upgrade even starts.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S1-reddit-rr/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S1-coverage
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-s1-coverage.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

kc -n calico-system get pods -l k8s-app=calico-node \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{"\n"}{end}' >"$TMP/raw" || exit 2
tr -d '\r' <"$TMP/raw" | grep . >"$TMP/pods" || exit 2
: >"$TMP/sessions"
while read -r pod node; do
  kc -n calico-system exec "$pod" -c calico-node -- birdcl -s /var/run/calico/bird.ctl show protocols \
    >"$TMP/protocols" </dev/null || exit 2
  # "Node_172_18_0_5 BGP master up 12:00:00 Established": the name ends with the peer's address.
  tr -d '\r' <"$TMP/protocols" | awk -v node="$node" '$2 == "BGP" && /Established/ {
    n = split($1, a, "_")
    if (n >= 4) printf "%s>%s.%s.%s.%s\n", node, a[n-3], a[n-2], a[n-1], a[n]
  }' >>"$TMP/sessions"
done <"$TMP/pods"
kp_py -c 'import json, sys; print(json.dumps({"bgp_sessions": sorted(set(sys.stdin.read().split()))}))' <"$TMP/sessions"
