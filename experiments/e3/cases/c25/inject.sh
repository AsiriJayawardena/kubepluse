#!/usr/bin/env bash
# c25, the change: somebody adds a rule to the cluster DNS that denies every name starting with "cache.". It was
# meant for servers on the internet, and it also hits the service `cache` of this cluster. CoreDNS reads the new
# setting by itself within about two minutes. One change, no waiting.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$CASE_DIR/../../../../testbed/lib.sh"
# shellcheck source=experiments/e3/cases/c25/scenario.env
. "$CASE_DIR/scenario.env"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=c25-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-c25-inject.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

kc -n kube-system get configmap coredns -o json >"$TMP/coredns.json"
kp_py -c '
import json, sys
text = json.load(open(sys.argv[1], encoding="utf-8"))["data"]["Corefile"]
rule = """.:53 {
    # Security review: the shops must not use public cache servers (cache.*).
    template ANY ANY {
        match "^cache[.]"
        rcode NXDOMAIN
        fallthrough
    }
"""
if text.count(".:53 {\n") != 1:
    sys.exit("the Corefile does not look as expected")
json.dump({"data": {"Corefile": text.replace(".:53 {\n", rule)}}, open(sys.argv[2], "w", encoding="utf-8"))
' "$(kp_native_path "$TMP/coredns.json")" "$(kp_native_path "$TMP/patch.json")"
kc -n kube-system patch configmap coredns --type merge --patch-file "$(kp_native_path "$TMP/patch.json")"
