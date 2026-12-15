#!/usr/bin/env bash
# Post-install smoke test for the chart on a SANDBOX kind cluster (CI job kind-smoke). Run it
# after `make install CONTEXT=<ctx>`; it upgrades and finally UNINSTALLS the release.
#
#   bash hack/smoke-chart.sh <context>
#
# 1. Installed state: CRDs Established; namespaces with their Pod Security levels; RBAC,
#    ServiceAccounts, PriorityClass and the core ConfigMap present; release deployed.
# 2. API-server validation of our CRDs (server-side dry-run): a valid UpgradeAssessment is
#    accepted; a bad targetVersion and scope=namespaces without namespaces are rejected (the
#    latter exercises the CEL rule, which kubeconform cannot check).
# 3. Upgrade keeps data: an UpgradeAssessment created before `hack/install.sh install` (upgrade
#    path, which re-applies the CRDs) still exists afterwards, and the revision increments.
# 4. Uninstall leaves no orphans: after `hack/install.sh uninstall`, no namespace, ClusterRole,
#    ClusterRoleBinding or PriorityClass of the release remains; the CRDs remain (documented).
#
# Section 1b covers /readyz, a heartbeat, NodeFacts and NodeReport per node; an UpgradeAssessment that
# reaches Completed is added with the core assessment run (platform-engineer, Done when).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$ROOT/testbed/lib.sh"
[ -f "$LIB" ] || {
  printf 'smoke-chart.sh: ERROR: %s not found; refusing to run without the sandbox check\n' "$LIB" >&2
  exit 1
}
# shellcheck source=../testbed/lib.sh
. "$LIB"
KP_LOG_TAG=smoke-chart

if [ $# -ne 1 ] || [ -z "$1" ]; then
  die "usage: bash hack/smoke-chart.sh <context>"
fi
CTX="$1"
require_sandbox_context "$CTX"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBEASUSER HELM_KUBEASGROUPS \
  HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME HELM_NAMESPACE
require_cmd helm
require_cmd kubectl

RELEASE="kubepulse"
RELEASE_NS="default"
SEL="app.kubernetes.io/instance=$RELEASE"
k() { kubectl --context "$CTX" "$@"; }
h() { helm --kube-context "$CTX" --namespace "$RELEASE_NS" "$@"; }

failures=0
ok() { log "ok: $*"; }
bad() {
  failures=$((failures + 1))
  log "FAIL: $*"
}
check() { # description command...
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then ok "$desc"; else bad "$desc"; fi
}
reject() { # description manifest-file: server-side dry-run must fail
  if k apply --dry-run=server -f "$(kp_native_path "$2")" >/dev/null 2>"$TMP/reject.err"; then
    bad "$1: accepted, expected rejection"
  else
    ok "$1: rejected ($(tr -d '\r' <"$TMP/reject.err" | head -n 1 | cut -c1-160))"
  fi
}
revision() { h status "$RELEASE" -o json | kp_py -c 'import json,sys; print(json.load(sys.stdin)["version"])'; }
psa_level() { k get namespace "$1" -o jsonpath='{.metadata.labels.pod-security\.kubernetes\.io/enforce}'; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ------------------------------------------------------------------ 1. installed state
log "1. installed state"
check "release $RELEASE is deployed" h status "$RELEASE"
for crd in upgradeassessments rolloutmonitors nodefacts nodereports; do
  check "CRD $crd Established" k wait --for condition=Established --timeout=60s "crd/$crd.kubepulse.example.io"
done
check "kubepulse-system enforces restricted" test "$(psa_level kubepulse-system)" = restricted
check "kubepulse-agent enforces privileged" test "$(psa_level kubepulse-agent)" = privileged
check "core config ConfigMap" k -n kubepulse-system get configmap kubepulse-core-config
check "ServiceAccounts" k get serviceaccount -n kubepulse-system kubepulse-core
check "agent ServiceAccount" k get serviceaccount -n kubepulse-agent kubepulse-agent
check "ClusterRoles" k get clusterrole kubepulse-core kubepulse-agent
check "PriorityClass" k get priorityclass kubepulse-agent-critical
# RBAC as the API server sees it: core can read nodes but never Secrets.
sa_core="system:serviceaccount:kubepulse-system:kubepulse-core"
can_i() { k auth can-i "$@" 2>/dev/null | tr -d '\r' || true; }
check "core can list nodes" test "$(can_i list nodes --as "$sa_core")" = yes
check "core cannot list secrets" test "$(can_i list secrets --as "$sa_core" -A)" = no
check "agent cannot get secrets" test "$(can_i get secrets --as system:serviceaccount:kubepulse-agent:kubepulse-agent -A)" = no

# ------------------------------------------------------------------ 1b. workloads
log "1b. workloads: core ready, one agent and canary per node, heartbeats, NodeFacts, NodeReport"
check "core Deployment available (within 180 s)" k -n kubepulse-system rollout status deploy/kubepulse-core --timeout=180s
check "agent DaemonSet rolled out" k -n kubepulse-agent rollout status ds/kubepulse-agent --timeout=180s
check "canary DaemonSet rolled out" k -n kubepulse-agent rollout status ds/kubepulse-canary --timeout=180s
nodes="$(k get nodes -o name | tr -d '\r' | sed 's|^node/||' | sort)"
node_count="$(printf '%s\n' "$nodes" | grep -c . || true)"
ds_ready() { test "$(k -n kubepulse-agent get ds "$1" -o jsonpath='{.status.numberReady}' 2>/dev/null)" = "$node_count"; }
check "agent ready on every node ($node_count)" wait_until 120 3 ds_ready kubepulse-agent
check "canary ready on every node ($node_count)" wait_until 120 3 ds_ready kubepulse-canary
facts_ready() { test -n "$(k get nodefacts "$1" -o jsonpath='{.status.collected_at}' 2>/dev/null | tr -d '\r')"; }
report_ready() {
  test "$(k get nodereport "$1" -o jsonpath='{.status.conditions[?(@.type=="Reporting")].status}' 2>/dev/null | tr -d '\r')" = True
}
for n in $nodes; do
  check "heartbeat Lease for $n" wait_until 60 3 k -n kubepulse-agent get lease "kubepulse-agent-$n"
  check "NodeFacts for $n has a status" wait_until 90 3 facts_ready "$n"
  check "NodeReport for $n reporting" wait_until 120 3 report_ready "$n"
done
# /readyz through a port-forward on a free port; the forward is stopped on exit.
# KUBEPULSE_SMOKE_PORT pins it; otherwise the first of 18080-18099 where nothing listens.
port_free() { ! (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
pf_port="${KUBEPULSE_SMOKE_PORT:-}"
if [ -z "$pf_port" ]; then
  for candidate in $(seq 18080 18099); do
    if port_free "$candidate"; then pf_port="$candidate"; break; fi
  done
fi
[ -n "$pf_port" ] || die "no free local port in 18080-18099; set KUBEPULSE_SMOKE_PORT"
k -n kubepulse-system port-forward svc/kubepulse-core "$pf_port:8080" >/dev/null 2>&1 &
pf_pid=$!
trap 'kill "$pf_pid" 2>/dev/null || true; rm -rf "$TMP"' EXIT
readyz_ok() { test "$(kp_curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$pf_port/readyz" 2>/dev/null)" = 200; }
check "core /readyz returns 200 (within 120 s)" wait_until 120 3 readyz_ok
kill "$pf_pid" 2>/dev/null || true
pvc_uid_before="$(k -n kubepulse-system get pvc kubepulse-core-data -o jsonpath='{.metadata.uid}' 2>/dev/null || true)"

# ------------------------------------------------------------------ 2. CRD validation in the API server
log "2. CRD validation (server-side dry-run)"
cat >"$TMP/ua-valid.yaml" <<'EOF'
apiVersion: kubepulse.example.io/v1alpha1
kind: UpgradeAssessment
metadata:
  name: kubepulse-smoke
spec:
  targetVersion: "1.38"
EOF
cat >"$TMP/ua-bad-version.yaml" <<'EOF'
apiVersion: kubepulse.example.io/v1alpha1
kind: UpgradeAssessment
metadata:
  name: kubepulse-smoke-bad-version
spec:
  targetVersion: v1.38
EOF
cat >"$TMP/ua-no-namespaces.yaml" <<'EOF'
apiVersion: kubepulse.example.io/v1alpha1
kind: UpgradeAssessment
metadata:
  name: kubepulse-smoke-no-namespaces
spec:
  targetVersion: "1.38"
  scope: namespaces
EOF
check "valid UpgradeAssessment accepted (dry-run)" k apply --dry-run=server -f "$(kp_native_path "$TMP/ua-valid.yaml")"
reject "targetVersion v1.38" "$TMP/ua-bad-version.yaml"
reject "scope namespaces without namespaces (CEL rule)" "$TMP/ua-no-namespaces.yaml"

# ------------------------------------------------------------------ 3. upgrade keeps data
log "3. upgrade keeps data"
k apply -f "$(kp_native_path "$TMP/ua-valid.yaml")" >/dev/null
uid_before="$(k get upgradeassessment kubepulse-smoke -o jsonpath='{.metadata.uid}')"
cm_before="$(k -n kubepulse-system get configmap kubepulse-core-config -o jsonpath='{.metadata.uid}')"
rev_before="$(revision)"
bash "$ROOT/hack/install.sh" install "$CTX"
rev_after="$(revision)"
uid_of() { k "$@" -o jsonpath='{.metadata.uid}' 2>/dev/null || true; }
check "revision increased ($rev_before -> $rev_after)" test "$rev_after" -gt "$rev_before"
check "UpgradeAssessment survived the upgrade (same uid)" test "$(uid_of get upgradeassessment kubepulse-smoke)" = "$uid_before"
check "core ConfigMap updated in place (same uid)" \
  test "$(uid_of -n kubepulse-system get configmap kubepulse-core-config)" = "$cm_before"
check "core data PVC survived the upgrade (same uid)" \
  test "$(uid_of -n kubepulse-system get pvc kubepulse-core-data)" = "$pvc_uid_before"
check "core is ready again after the upgrade" k -n kubepulse-system rollout status deploy/kubepulse-core --timeout=180s

# ------------------------------------------------------------------ 4. uninstall leaves no orphans
log "4. uninstall leaves no orphaned cluster-scoped objects"
bash "$ROOT/hack/install.sh" uninstall "$CTX"
ns_gone() { ! k get namespace kubepulse-system kubepulse-agent >/dev/null 2>&1; }
check "namespaces kubepulse-system and kubepulse-agent deleted (within 300 s)" wait_until 300 5 ns_gone
left="$(k get namespaces,clusterroles,clusterrolebindings,priorityclasses -l "$SEL" -o name 2>/dev/null | tr -d '\r' || true)"
if [ -z "$left" ]; then
  ok "no cluster-scoped objects of the release remain"
else
  bad "orphans: $(printf '%s' "$left" | tr '\n' ' ')"
fi
crds="$(k get crd -l app.kubernetes.io/part-of=kubepulse -o name 2>/dev/null | tr -d '\r' | wc -l | tr -d ' ' || true)"
check "the 4 CRDs remain, as documented (found $crds)" test "$crds" = 4
k delete upgradeassessment kubepulse-smoke --ignore-not-found >/dev/null

if [ "$failures" -gt 0 ]; then
  die "$failures smoke check(s) failed"
fi
log "all smoke checks passed"
