#!/usr/bin/env bash
# Opt-in smoke test of approved fixes from end to end (ADR-0011; api.md, "Fixes") on a SANDBOX kind cluster with
# Kubernetes 1.30 or newer: core plans, a person approves over the API, the fixer changes the workload, core
# judges, and what does not work is undone. NOT part of CI and NOT run by `make test`.
#
#   bash hack/smoke-approve.sh kind-kubepulse-default                      # every case, about 75 minutes
#   bash hack/smoke-approve.sh kind-kubepulse-default works paused         # some of them
#   KP_MODEL=large bash hack/smoke-approve.sh kind-kubepulse-default works # the in-cluster model picks the fix
#   bash hack/smoke-approve.sh kind-kubepulse-default by_hand              # breaks an app; you fix it in the dashboard
#   KP_KEEP=1 ...                                                          # do not uninstall at the end
#
# Needs: the KubePulse images loaded (`make images CONTEXT=<ctx>`). The test workloads run core's image, so
# nothing else is pulled; with KP_MODEL (a preset of remediation.localModel) the model server's image and the
# model are. It installs or upgrades KubePulse and UNINSTALLS it at the end, data included, unless KP_KEEP=1.
#
# The cases are in hack/smoke_approve.py: a fix that works while core restarts, one that does not help, a person who
# undoes, somebody else who changes the same field, the pause, a finding before an upgrade, core that is gone, the
# fixer that is gone, and the feature switched off in the middle, for good or for a while. `switched_off` must be the last one: it leaves the feature off.
# `by_hand` runs only when it is named; set KUBEPULSE_DASHBOARD_TOKEN yourself for it, to sign in with.
# KP_OUT=FILE keeps the results (times, picks, verdicts) as JSON.
#
# hack/smoke-fixer.sh tests the other half: the permissions, both admission policies and the fixer alone.
#
# Safety (AGENTS.md, Cluster safety): the context is required, must match .claude/sandbox-contexts (testbed/lib.sh
# require_sandbox_context) and is pinned on every kubectl and helm call. The dashboard token is made here, handed to
# hack/install.sh and the cases through the environment, and never printed or written to a file.
#
# Exit codes: 0 every case passed, 1 a case failed or the installation did not work.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$ROOT/testbed/lib.sh"
[ -f "$LIB" ] || {
  printf 'smoke-approve.sh: ERROR: %s not found; refusing to run without the sandbox check\n' "$LIB" >&2
  exit 1
}
# shellcheck source=../testbed/lib.sh
. "$LIB"
# shellcheck disable=SC2034  # read by log() in lib.sh
KP_LOG_TAG=smoke-approve

if [ $# -lt 1 ] || [ -z "$1" ]; then
  die "usage: bash hack/smoke-approve.sh <context> [case...]"
fi
CTX="$1"
shift
require_sandbox_context "$CTX"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBEASUSER HELM_KUBEASGROUPS \
  HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME HELM_NAMESPACE
require_cmd helm
require_cmd kubectl
require_cmd curl

NS="kubepulse-system"
WORKLOADS="kubepulse-approve"
PORT="${KP_PORT:-18110}"
PRESET="${KP_MODEL:-}"
case "$PRESET" in '' | tiny | default | better | large) ;; *) die "KP_MODEL is a preset: tiny, default, better or large" ;; esac
k() { kubectl --context "$CTX" "$@"; }

MSYS_NO_PATHCONV=1 k get --raw /apis/admissionregistration.k8s.io/v1 2>/dev/null | grep '"validatingadmissionpolicies"' >/dev/null ||
  die "$CTX has no ValidatingAdmissionPolicy v1: approved fixes need Kubernetes 1.30 or newer"
(exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null && die "port $PORT is taken; set KP_PORT"

TMP="$(mktemp -d)"
FORWARD=""
OURS=""  # set when this run begins to install: only then may it uninstall
# shellcheck disable=SC2329  # called by the trap
cleanup() {
  [ -z "$FORWARD" ] || kill "$FORWARD" 2>/dev/null || true
  rm -rf "$TMP"
  [ -n "$OURS" ] || return 0
  k delete namespace "$WORKLOADS" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  [ -n "${KP_KEEP:-}" ] || bash "$ROOT/hack/install.sh" uninstall "$CTX" >&2 || log "uninstalling did not work"
}
trap cleanup EXIT

# The dashboard token of this run. install.sh creates the Secret with it, and keeps the one of an earlier
# installation, whose token nobody knows here.
if [ -z "${KUBEPULSE_DASHBOARD_TOKEN:-}" ]; then
  if helm --kube-context "$CTX" --namespace default status kubepulse >/dev/null 2>&1; then
    die "KubePulse is installed already: set KUBEPULSE_DASHBOARD_TOKEN, or run 'bash hack/install.sh uninstall $CTX' first"
  fi
  KUBEPULSE_DASHBOARD_TOKEN="$(kp_py -c 'import secrets; print(secrets.token_urlsafe(32))' | tr -d '\r')"
fi
export KUBEPULSE_DASHBOARD_TOKEN

{
  cat <<EOF
remediation:
  fix:
    enabled: true
    namespaces: [$WORKLOADS]
    maxPerHour: 20
    model: $([ -n "$PRESET" ] && echo true || echo false)
EOF
  if [ -n "$PRESET" ]; then
    printf '  localModel:\n    enabled: true\n    preset: %s\n' "$PRESET"
    [ "$PRESET" != large ] || printf '    timeoutSeconds: 900\n'
  fi
} >"$TMP/on.yaml"
OURS=1
# The chart puts a Role into every listed namespace, so it has to be there first.
k get namespace "$WORKLOADS" >/dev/null 2>&1 || k create namespace "$WORKLOADS" >/dev/null
log "installing with approved fixes for the namespace $WORKLOADS${PRESET:+ and the in-cluster model ($PRESET)} (context $CTX)"
KUBEPULSE_EXTRA_VALUES="$TMP/on.yaml" bash "$ROOT/hack/install.sh" install "$CTX" --dashboard-token || die "hack/install.sh failed"
# Images are loaded under the same tag, so a release that was there keeps its old pods without this.
k -n "$NS" rollout restart deploy/kubepulse-core deploy/kubepulse-fixer >/dev/null
k -n "$NS" rollout status deploy/kubepulse-core --timeout=300s >&2 || die "core is not ready"
k -n "$NS" rollout status deploy/kubepulse-fixer --timeout=300s >&2 || die "the fixer is not ready"
if [ -n "$PRESET" ]; then
  k -n "$NS" rollout status deploy/kubepulse-llm --timeout=1800s >&2 || die "the model server is not ready"
fi

# A port-forward ends with its pod, and core's pod is replaced on purpose.
while true; do
  kubectl --context "$CTX" -n "$NS" port-forward svc/kubepulse-core "$PORT:8080" </dev/null >/dev/null 2>&1 &
  wait $! || true
  sleep 1
done &
FORWARD=$!
trap 'pkill -P "$FORWARD" 2>/dev/null || true; cleanup' EXIT
answers() { curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:$PORT/readyz" 2>/dev/null; }
wait_until 120 2 answers || die "core does not answer on port $PORT"

export KP_URL="http://127.0.0.1:$PORT"
KP_SWITCH_OFF="bash $(printf %q "$ROOT/hack/install.sh") install $(printf %q "$CTX") --dashboard-token"
KP_SWITCH_ON="KUBEPULSE_EXTRA_VALUES=$(printf %q "$TMP/on.yaml") $KP_SWITCH_OFF"
export KP_SWITCH_OFF KP_SWITCH_ON
rc=0
KP_MODEL="${PRESET:+1}" kp_py -I "$ROOT/hack/smoke_approve.py" "$CTX" "$@" || rc=$?
if [ "$rc" -ne 0 ]; then
  log "core's and the fixer's last lines:"
  k -n "$NS" logs deploy/kubepulse-core --tail=40 2>&1 | cut -c1-300 >&2 || true
  k -n "$NS" logs deploy/kubepulse-fixer --tail=40 2>&1 | cut -c1-300 >&2 || true
fi
exit "$rc"
