#!/usr/bin/env bash
# Install, upgrade or remove KubePulse on a SANDBOX cluster (make install / make uninstall).
#
#   bash hack/install.sh install   <context>   # helm upgrade --install with ci/kind-values.yaml
#   bash hack/install.sh uninstall <context>   # helm uninstall; CRDs stay (chart README, CRDs)
#
# Safety (AGENTS.md, Cluster safety): the context is required, must match
# .claude/sandbox-contexts (testbed/lib.sh require_sandbox_context), and is pinned on every
# helm and kubectl call. Environment overrides that could redirect helm to another cluster are
# cleared. There is no pass-through of extra helm flags, so nothing can override the pinned
# context.
#
# Namespaces (chart README, Namespaces): the chart creates and owns kubepulse-system and
# kubepulse-agent. The Helm release record lives in namespace "default", which always exists,
# so no --create-namespace is used and uninstall leaves no namespace behind.
#
# CRDs: Helm installs charts/kubepulse/crds/ on the first install only and never upgrades them.
# On an upgrade this script applies them first with server-side apply, which is the step the
# README asks users to run by hand.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$ROOT/testbed/lib.sh"
if [ ! -f "$LIB" ]; then
  # Fail closed: without lib.sh the sandbox check cannot run.
  printf 'install.sh: ERROR: %s not found; refusing to touch any cluster without the sandbox check\n' "$LIB" >&2
  exit 1
fi
# shellcheck source=../testbed/lib.sh
. "$LIB"
KP_LOG_TAG=install

RELEASE="kubepulse"
RELEASE_NS="default"
CHART="$KP_ROOT/charts/kubepulse"
VALUES="$CHART/ci/kind-values.yaml"
TIMEOUT="10m"

usage() {
  printf 'usage: bash hack/install.sh install|uninstall <context>\n' >&2
  printf '       (make install CONTEXT=kind-kubepulse-default)\n' >&2
  exit 2
}

[ $# -eq 2 ] || usage
ACTION="$1"
CTX="$2"
case "$ACTION" in install | uninstall) ;; *) usage ;; esac
[ -n "$CTX" ] || die "a context is required, for example: make $ACTION CONTEXT=kind-kubepulse-default (the current kubectl context is never used implicitly)"

# 1. Sandbox check before any helm or kubectl call that talks to a cluster.
require_sandbox_context "$CTX"

# 2. Nothing may redirect helm away from the pinned context.
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBEASUSER HELM_KUBEASGROUPS \
  HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME HELM_NAMESPACE

require_cmd helm "run 'bash hack/tools.sh helm'"
require_cmd kubectl

current="$(kubectl config current-context 2>/dev/null | tr -d '\r')" || current=""
log "current kubectl context: ${current:-<none>}; this script changes only: $CTX (pinned)"
kubectl config get-contexts -o name 2>/dev/null | tr -d '\r' | grep -qxF -- "$CTX" ||
  die "context '$CTX' is not in your kubeconfig (is the cluster up? make testbed-up PROFILE=...)"

h() { helm --kube-context "$CTX" --namespace "$RELEASE_NS" "$@"; }
k() { kubectl --context "$CTX" "$@"; }

release_exists() { h status "$RELEASE" >/dev/null 2>&1; }

apply_crds() {
  log "applying CRDs (server-side apply; Helm never upgrades crds/)"
  k apply --server-side --force-conflicts --field-manager kubepulse-install -f "$CHART/crds/"
  local crd
  for crd in upgradeassessments rolloutmonitors nodefacts nodereports; do
    k wait --for condition=Established --timeout=120s "crd/$crd.kubepulse.example.io"
  done
}

case "$ACTION" in
  install)
    if release_exists; then
      log "release $RELEASE exists in namespace $RELEASE_NS: upgrading"
      apply_crds
    else
      log "installing release $RELEASE (release record in namespace $RELEASE_NS; Helm installs the CRDs)"
    fi
    h upgrade --install "$RELEASE" "$CHART" \
      --values "$VALUES" \
      --wait --timeout "$TIMEOUT" \
      --history-max 10
    h status "$RELEASE" | sed -n '1,8p' >&2
    ;;
  uninstall)
    if ! release_exists; then
      log "release $RELEASE not found in namespace $RELEASE_NS on $CTX: nothing to uninstall"
      exit 0
    fi
    h uninstall "$RELEASE" --wait --timeout "$TIMEOUT"
    log "uninstalled. The CRDs remain by design (chart README, CRDs); remove them, and every"
    log "UpgradeAssessment, RolloutMonitor, NodeFacts and NodeReport with them, only if you mean to:"
    log "  kubectl --context $CTX delete crd -l app.kubernetes.io/part-of=kubepulse"
    ;;
esac
