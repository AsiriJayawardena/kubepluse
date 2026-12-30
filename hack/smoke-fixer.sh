#!/usr/bin/env bash
# Opt-in smoke test of approved fixes (remediation.fix, ADR-0011) on a SANDBOX kind cluster with Kubernetes 1.30
# or newer. It proves what no render can: that both admission policies compile and refuse what they should, that
# the permissions are the ones the fixer needs, and that the fixer makes, watches and undoes a change.
# NOT part of CI and NOT run by `make test`.
#
#   bash hack/smoke-fixer.sh kind-kubepulse-default
#
# Needs: the KubePulse images loaded (`make images CONTEXT=<ctx>`). Nothing else is pulled: the test workload runs
# core's image. It installs or upgrades KubePulse and UNINSTALLS it at the end, data included.
#
# 1. Installs without the switch, with dashboard token auth: nothing of the feature exists, and core may not write
#    a workload.
# 2. Switches approved fixes on for one namespace and one ConfigMap elsewhere: the fixer is ready, holds its Lease
#    and serves its metrics, and both policies are in force without type-check warnings.
# 3. `kubectl auth can-i` as core and as the fixer, both ways: what they need and what they must not have.
# 4. kubepulse-fixer-guard, as the fixer: a pod template that gains hostNetwork, another ServiceAccount, a hostPath,
#    a privileged container and so on is refused; harmless changes pass. Then the fixer gets the ClusterRole admin
#    in a namespace that is not listed, and the guard refuses every write there all the same.
# 5. kubepulse-fix-approval, as the cluster admin: creating, approving and deleting a RemediationFix with kubectl
#    are refused.
# 6. One fix from the plan to the undo. This script plays core's part (kubectl --as core's ServiceAccount) while
#    core is scaled to 0, so it tests the fixer whatever core can do already.
# 7. Switching off removes every object of the feature. Switched on again, an uninstall with a RemediationFix in
#    the namespace neither hangs nor leaves a policy behind.
#
# The requests of steps 4 and 5 are server-side dry runs where the answer must be no, so a hole in a policy changes
# nothing. The two test namespaces (kubepulse-smoke-fix, kubepulse-smoke-other) are deleted on every way out.
#
# Safety (AGENTS.md, Cluster safety): the context is required, must match .claude/sandbox-contexts
# (testbed/lib.sh require_sandbox_context) and is pinned on every kubectl and helm call. This script never reads a
# Secret or a token: it impersonates the ServiceAccounts with the rights of the kind admin.
#
# Exit codes: 0 all checks passed, 1 a check failed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$ROOT/testbed/lib.sh"
[ -f "$LIB" ] || {
  printf 'smoke-fixer.sh: ERROR: %s not found; refusing to run without the sandbox check\n' "$LIB" >&2
  exit 1
}
# shellcheck source=../testbed/lib.sh
. "$LIB"
# shellcheck disable=SC2034  # read by log() in lib.sh
KP_LOG_TAG=smoke-fixer

if [ $# -ne 1 ] || [ -z "$1" ]; then
  die "usage: bash hack/smoke-fixer.sh <context>"
fi
CTX="$1"
require_sandbox_context "$CTX"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBEASUSER HELM_KUBEASGROUPS \
  HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME HELM_NAMESPACE
require_cmd helm
require_cmd kubectl

NS="kubepulse-system"
LISTED="kubepulse-smoke-fix"
OTHER="kubepulse-smoke-other"
SEL="app.kubernetes.io/instance=kubepulse"
FIXER="system:serviceaccount:$NS:kubepulse-fixer"
CORE="system:serviceaccount:$NS:kubepulse-core"
FIXES="remediationfixes.kubepulse.example.io"
FIX="fx-0000000000000001"
SPEC="/spec/template/spec"
k() { kubectl --context "$CTX" "$@"; }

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

TMP="$(mktemp -d)"
core_rests=""
cleanup() {
  if [ -n "$core_rests" ]; then k -n "$NS" scale deploy/kubepulse-core --replicas=1 >/dev/null 2>&1 || true; fi
  k delete namespace "$LISTED" "$OTHER" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

json() { # text -> the path of a file with it, as kubectl needs it; @ stands for the pod template's spec
  printf '%s' "${1//@/$SPEC}" >"$TMP/arg.json"
  kp_native_path "$TMP/arg.json"
}
refused() { # description policy part-of-the-message command...: the named policy must refuse the command
  local desc="$1" policy="$2" want="$3" out
  shift 3
  if out="$("$@" 2>&1)"; then
    bad "$desc: accepted, expected a refusal"
  elif [[ "$out" == *"'$policy'"* && "$out" == *"$want"* ]]; then
    ok "$desc: refused"
  else
    bad "$desc: refused for another reason: $(printf '%s' "$out" | tr -d '\r' | head -n 1 | cut -c1-240)"
  fi
}
may() { # yes|no account verb resource can-i-args...
  local want="$1" who="$2" got
  shift 2
  got="$(k auth can-i "$@" --as "system:serviceaccount:$NS:$who" 2>/dev/null | tr -d '\r' || true)"
  if [ "${got%% *}" = "$want" ]; then ok "$who: $*: $want"; else bad "$who: $*: ${got:-no answer}, expected $want"; fi
}
feature_objects() { # every object of the feature that the cluster has
  local all kinds="deployments,services,serviceaccounts,roles,rolebindings,networkpolicies,clusterroles,clusterrolebindings"
  all="$(k get "$kinds,validatingadmissionpolicies,validatingadmissionpolicybindings" -A -l "$SEL" -o name 2>"$TMP/get.err")" ||
    die "could not list the chart's objects: $(head -n 1 "$TMP/get.err")"
  tr -d '\r' <<<"$all" | grep -E 'fixer|fix-approval|core-fixes' || true
}
nothing_left() { # when
  local left
  left="$(feature_objects)"
  if [ -z "$left" ]; then ok "$1: nothing of the feature is there"; else bad "$1, but there: $(tr '\n' ' ' <<<"$left")"; fi
}
install() { # [values-file]
  KUBEPULSE_EXTRA_VALUES="${1:-}" bash "$ROOT/hack/install.sh" install "$CTX" --dashboard-token || die "hack/install.sh failed"
}

MSYS_NO_PATHCONV=1 k get --raw /apis/admissionregistration.k8s.io/v1 2>/dev/null | grep '"validatingadmissionpolicies"' >/dev/null ||
  die "$CTX has no ValidatingAdmissionPolicy v1: approved fixes need Kubernetes 1.30 or newer"

# ------------------------------------------------------------------ 1. off
log "1. approved fixes off (context $CTX)"
install
nothing_left "off"
# What a run that failed half-way has left. With the feature off, no policy protects the old fix.
k delete namespace "$LISTED" "$OTHER" --ignore-not-found >/dev/null
k -n "$NS" delete "$FIXES" "$FIX" --ignore-not-found >/dev/null
may no kubepulse-core patch deployments.apps -A
may no kubepulse-core create "$FIXES" -n "$NS"

# ------------------------------------------------------------------ 2. on
log "2. approved fixes on for namespace $LISTED and ConfigMap $OTHER/listed"
image="$(k -n "$NS" get deploy/kubepulse-core -o jsonpath='{.spec.template.spec.containers[0].image}')"
workload() { # namespace
  cat <<EOF
apiVersion: v1
kind: Namespace
metadata: {name: $1}
---
apiVersion: v1
kind: ConfigMap
metadata: {name: listed, namespace: $1}
data: {key: value}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: web, namespace: $1}
spec:
  replicas: 1
  selector: {matchLabels: {app: web}}
  template:
    metadata: {labels: {app: web}}
    spec:
      terminationGracePeriodSeconds: 1
      initContainers:
        - name: init
          image: $image
          command: ["python", "-c", "pass"]
          securityContext: {allowPrivilegeEscalation: false}
      containers:
        - name: app
          image: $image
          command: ["python", "-c", "import time; time.sleep(1e9)"]
          resources: {limits: {memory: 64Mi}}
          securityContext: {allowPrivilegeEscalation: false}
EOF
}
{
  workload "$LISTED"
  printf -- '---\n'
  workload "$OTHER"
} >"$TMP/workloads.yaml"
k apply -f "$(kp_native_path "$TMP/workloads.yaml")" >/dev/null
check "the test workload runs" k -n "$LISTED" rollout status deploy/web --timeout=120s
cat >"$TMP/values.yaml" <<EOF
remediation:
  fix:
    enabled: true
    namespaces: [$LISTED]
    objects:
      - {apiVersion: v1, kind: ConfigMap, namespace: $OTHER, name: listed}
EOF
install "$TMP/values.yaml"
if k -n "$NS" rollout status deploy/kubepulse-fixer --timeout=180s >/dev/null 2>&1; then
  ok "the fixer is ready"
else
  bad "the fixer is not ready after 180 s"
  k -n "$NS" logs deploy/kubepulse-fixer --tail=20 2>&1 || true
  k -n "$NS" get pods -l app.kubernetes.io/component=fixer 2>&1 || true
  exit 1
fi
holds_lease() { [ -n "$(k -n "$NS" get lease kubepulse-fixer -o jsonpath='{.spec.holderIdentity}' 2>/dev/null)" ]; }
check "the fixer holds its Lease" wait_until 60 3 holds_lease
metrics() {
  k -n "$NS" exec deploy/kubepulse-fixer -- python -c \
    'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8081/metrics", timeout=5).read().decode())' |
    grep 'kubepulse_fixer_' >/dev/null
}
check "the fixer serves kubepulse_fixer_* metrics" metrics
for policy in kubepulse-fixer-guard kubepulse-fix-approval; do
  type_checked() { [ -n "$(k get validatingadmissionpolicy "$policy" -o jsonpath='{.status.observedGeneration}' 2>/dev/null)" ]; }
  check "$policy: the API server has type-checked it" wait_until 60 3 type_checked
  warnings="$(k get validatingadmissionpolicy "$policy" -o jsonpath='{.status.typeChecking.expressionWarnings}' 2>/dev/null || true)"
  if [ -z "$warnings" ]; then ok "$policy: no type-check warnings"; else bad "$policy: $(cut -c1-300 <<<"$warnings")"; fi
done

# ------------------------------------------------------------------ 3. permissions
log "3. permissions, as the API server sees them"
fixer="kubepulse-fixer"
for kind in deployments.apps statefulsets.apps daemonsets.apps poddisruptionbudgets.policy; do
  may yes "$fixer" get "$kind" -n "$LISTED"
  may yes "$fixer" patch "$kind" -n "$LISTED"
  may no "$fixer" patch "$kind" -n "$OTHER"
done
may yes "$fixer" get replicasets.apps -n "$LISTED"
may yes "$fixer" patch configmap/listed -n "$OTHER"
may yes "$fixer" list "$FIXES" -n "$NS"
may yes "$fixer" patch "$FIXES" --subresource=status -n "$NS"
may yes "$fixer" create leases.coordination.k8s.io -n "$NS"
may yes "$fixer" update leases.coordination.k8s.io/kubepulse-fixer -n "$NS"
may no "$fixer" update leases.coordination.k8s.io/kubepulse-core-leader -n "$NS"
may no "$fixer" patch "$FIXES" -n "$NS"
may no "$fixer" create "$FIXES" -n "$NS"
may no "$fixer" delete "$FIXES" -n "$NS"
may no "$fixer" create deployments.apps -n "$LISTED"
may no "$fixer" delete deployments.apps -n "$LISTED"
may no "$fixer" patch replicasets.apps -n "$LISTED"
may no "$fixer" patch configmaps -n "$LISTED"
may no "$fixer" patch configmap/other -n "$OTHER"
may no "$fixer" patch deployments.apps -n "$NS"
may no "$fixer" patch deployments.apps -n kube-system
may no "$fixer" get secrets -n "$LISTED"
may no "$fixer" get secrets -n "$NS"
may no "$fixer" get pods -n "$LISTED"
may no "$fixer" create pods --subresource=exec -n "$LISTED"
may no "$fixer" create serviceaccounts --subresource=token -n "$LISTED"
may no "$fixer" delete validatingadmissionpolicies.admissionregistration.k8s.io
for verb in get list watch create patch delete; do may yes kubepulse-core "$verb" "$FIXES" -n "$NS"; done
may no kubepulse-core update "$FIXES" -n "$NS"
may yes kubepulse-core get leases.coordination.k8s.io/kubepulse-fixer -n "$NS"
may no kubepulse-core patch "$FIXES" --subresource=status -n "$NS"
may no kubepulse-core create "$FIXES" -n "$LISTED"
may no kubepulse-core patch deployments.apps -n "$LISTED"
may no kubepulse-core get secrets -n "$NS"

# ------------------------------------------------------------------ 4. the guard
log "4. kubepulse-fixer-guard, as the fixer"
as_fixer() { k --as "$FIXER" "$@" --dry-run=server; }
patch_web() { as_fixer -n "$LISTED" patch deployment web --type=json --patch-file "$(json "$1")"; }
HOST_NETWORK='[{"op":"add","path":"@/hostNetwork","value":true}]'
in_force() { ! patch_web "$HOST_NETWORK" >/dev/null 2>&1; }
check "the guard is in force" wait_until 30 2 in_force
template() { # description part-of-the-message json-patch: this change of the pod template must be refused
  refused "a pod template that gains $1" kubepulse-fixer-guard "$2" patch_web "$3"
}
template "hostNetwork" hostNetwork "$HOST_NETWORK"
template "hostPID" hostPID '[{"op":"add","path":"@/hostPID","value":true}]'
template "hostIPC" hostIPC '[{"op":"add","path":"@/hostIPC","value":true}]'
template "another ServiceAccount" ServiceAccount '[{"op":"add","path":"@/serviceAccountName","value":"boss"}]'
template "a hostPath volume" hostPath '[{"op":"add","path":"@/volumes","value":[{"name":"h","hostPath":{"path":"/etc"}}]}]'
template "a privileged container" privileged '[{"op":"replace","path":"@/containers/0/securityContext","value":{"privileged":true}}]'
template "a privileged init container" privileged '[{"op":"replace","path":"@/initContainers/0/securityContext","value":{"privileged":true}}]'
template "privilege escalation" escalation '[{"op":"remove","path":"@/containers/0/securityContext/allowPrivilegeEscalation"}]'
template "a capability" capability '[{"op":"add","path":"@/containers/0/securityContext/capabilities","value":{"add":["NET_ADMIN"]}}]'
check "another memory limit, toleration and image pass" patch_web '[
  {"op":"replace","path":"@/containers/0/resources/limits/memory","value":"96Mi"},
  {"op":"add","path":"@/tolerations","value":[{"key":"smoke","operator":"Exists"}]},
  {"op":"replace","path":"@/containers/0/image","value":"example.org/app:1"}]'
check "the listed ConfigMap passes" as_fixer -n "$OTHER" patch configmap listed --type=merge --patch-file "$(json '{"data":{"key":"new"}}')"
# RBAC alone would allow all of this.
k -n "$OTHER" create rolebinding smoke-wide --clusterrole=admin --serviceaccount="$NS:kubepulse-fixer" >/dev/null
wide() { [ "$(k auth can-i delete deployments.apps -n "$OTHER" --as "$FIXER" 2>/dev/null | tr -d '\r')" = yes ]; }
check "the fixer has the ClusterRole admin in $OTHER for a moment" wait_until 30 2 wide
LIST="may only update what remediation.fix lists"
outside() { refused "with permissions that are too wide: $1" kubepulse-fixer-guard "$LIST" as_fixer -n "$OTHER" "${@:2}"; }
outside "a Deployment that is not listed" patch deployment web --type=merge --patch-file "$(json '{"spec":{"replicas":2}}')"
outside "scaling" scale deployment web --replicas=2
outside "deleting" delete deployment web
outside "creating" create configmap new --from-literal=a=b
k -n "$OTHER" delete rolebinding smoke-wide >/dev/null

# ------------------------------------------------------------------ 5. approvals
log "5. kubepulse-fix-approval, as the cluster admin"
# Core would look after RemediationFix objects itself, so it rests until step 7.
core_rests=1
k -n "$NS" scale deploy/kubepulse-core --replicas=0 >/dev/null
core_gone() { [ -z "$(k -n "$NS" get pods -l app.kubernetes.io/component=core -o name 2>/dev/null)" ]; }
check "core is scaled to 0" wait_until 90 3 core_gone
web() { k -n "$LISTED" get deploy web -o jsonpath="$1" 2>/dev/null | tr -d '\r'; }
MEMORY='{.spec.template.spec.containers[0].resources.limits.memory}'
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
cat >"$TMP/candidates.json" <<EOF
[{"id": "A1", "action": "raise_memory_limit", "holdSeconds": 0, "waitSeconds": 600,
  "target": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "$LISTED", "name": "web", "uid": "$(web '{.metadata.uid}')"},
  "operations": [
    {"op": "test", "path": "$SPEC/containers/0/resources/limits/memory", "value": "64Mi"},
    {"op": "replace", "path": "$SPEC/containers/0/resources/limits/memory", "value": "96Mi"}]}]
EOF
# The hash comes from the fixer's own code, in its own pod.
HASH="$(k -n "$NS" exec -i deploy/kubepulse-fixer -- python -c 'import json, sys
from kubepulse.fixer.model import parse_candidates, plan_hash
print(plan_hash(parse_candidates(json.load(sys.stdin))))' <"$TMP/candidates.json" | tr -d '\r')" || true
[[ "$HASH" =~ ^[0-9a-f]{64}$ ]] || die "no plan hash from the fixer's pod: ${HASH:0:120}"
printf '{"apiVersion": "kubepulse.example.io/v1alpha1", "kind": "RemediationFix",
  "metadata": {"name": "%s", "namespace": "%s"},
  "spec": {"trigger": {"type": "finding", "id": "f_0000000000000001"}, "planHash": "%s",
    "expiresAt": "%s", "withdrawn": false, "candidates": %s}}' "$FIX" "$NS" "$HASH" \
  "$(date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%SZ)" "$(cat "$TMP/candidates.json")" >"$TMP/fix.json"
fix_file="$(kp_native_path "$TMP/fix.json")"
patch_fix() { k -n "$NS" patch "$FIXES" "$FIX" --type=merge --patch-file "$(json "$1")" "${@:2}"; }
APPROVAL='{"spec":{"approval":{"candidateId":"A1","planHash":"'$HASH'","at":"'$(now)'","by":"smoke"}}}'
approval() { refused "$1" kubepulse-fix-approval "$2" "${@:3}"; }
approval "creating a fix with kubectl" "creates a RemediationFix" k create --dry-run=server -f "$fix_file"
if k --as "$CORE" create -f "$fix_file" >/dev/null; then ok "core creates a fix"; else die "core could not create a RemediationFix"; fi
phase_is() { [ "$(k -n "$NS" get "$FIXES" "$FIX" -o jsonpath='{.status.phase}' 2>/dev/null | tr -d '\r')" = "$1" ]; }
reaches() { # phase seconds
  if wait_until "$2" 2 phase_is "$1"; then
    ok "the fix reaches the phase $1"
  else
    bad "the fix does not reach the phase $1 within $2 s: $(k -n "$NS" get "$FIXES" "$FIX" -o jsonpath='{.status}' | cut -c1-600)"
  fi
}
reaches Checked 60
approval "approving a fix with kubectl" "changes the spec of a RemediationFix" patch_fix "$APPROVAL" --dry-run=server
approval "writing its status with kubectl" "writes the status" patch_fix '{"status":{"phase":"Done"}}' --subresource=status --dry-run=server
approval "deleting a fix with kubectl" "deletes a RemediationFix" k -n "$NS" delete "$FIXES" "$FIX" --dry-run=server
check "a label from an admin passes" patch_fix '{"metadata":{"labels":{"smoke":"yes"}}}' --dry-run=server

# ------------------------------------------------------------------ 6. one fix, start to undo
log "6. one fix from the plan to the undo"
check "the dry run passed" test "$(k -n "$NS" get "$FIXES" "$FIX" -o jsonpath='{.status.checks[0].result}')" = pass
check "nothing changed before the approval" test "$(web "$MEMORY")" = 64Mi
APPROVAL='{"spec":{"approval":{"candidateId":"A1","planHash":"'$HASH'","at":"'$(now)'","by":"smoke"}}}'
check "core approves" patch_fix "$APPROVAL" --as "$CORE"
reaches Verifying 60
check "the change is made" test "$(web "$MEMORY")" = 96Mi
check "core says that it does not work" patch_fix \
  '{"spec":{"verdict":{"result":"does_not_work","detail":"smoke test","at":"'"$(now)"'"}}}' --as "$CORE"
reaches Done 90
check "the old value is back" test "$(web "$MEMORY")" = 64Mi
check "the undo is on record" test "$(k -n "$NS" get "$FIXES" "$FIX" -o jsonpath='{.status.undo.result}')" = restored

# ------------------------------------------------------------------ 7. off, on, uninstall
log "7. switching off and uninstalling"
install
core_rests=""
nothing_left "off again"
install "$TMP/values.yaml"
check "the RemediationFix is still there" k -n "$NS" get "$FIXES" "$FIX"
check "both policies are back" k get validatingadmissionpolicy kubepulse-fixer-guard kubepulse-fix-approval
bash "$ROOT/hack/install.sh" uninstall "$CTX" || bad "hack/install.sh uninstall failed"
ns_gone() { ! k get namespace "$NS" >/dev/null 2>&1; }
check "$NS is gone, RemediationFix included (within 300 s)" wait_until 300 5 ns_gone
nothing_left "uninstalled"

if [ "$failures" -gt 0 ]; then
  die "$failures smoke check(s) failed"
fi
log "all smoke checks passed"
