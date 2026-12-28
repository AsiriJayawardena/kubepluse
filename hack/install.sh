#!/usr/bin/env bash
# Install, upgrade or remove KubePulse on a SANDBOX cluster (make install / make uninstall).
#
#   bash hack/install.sh install   <context>   # helm upgrade --install with ci/kind-values.yaml
#   bash hack/install.sh install   <context> --dashboard-token   # same, with dashboard.auth.mode=token
#   bash hack/install.sh uninstall <context>   # helm uninstall; CRDs stay (chart README, CRDs)
#
# --dashboard-token (opt-in; sandbox contexts only, like everything here): creates the Secret
# kubepulse-system/kubepulse-dashboard-token with a random token (32 bytes from the OS CSPRNG,
# URL-safe base64) unless it already exists, then installs with dashboard.auth.mode=token. The
# token goes from Python's `secrets` module through a pipe straight into `kubectl create -f -`:
# it is never printed, echoed, logged, passed as an argument or written to disk, and this script
# never reads the Secret back. It prints the command you can run yourself to read it.
# An unattended run on a throwaway cluster (experiments/e2) sets KUBEPULSE_DASHBOARD_TOKEN itself:
# the Secret is then created with that value (32 to 256 URL-safe characters, passed through the
# environment only), so the caller can use the API without anyone reading the Secret. The chart
# creates kubepulse-system, so on a first install the release is installed once without token
# auth (and without approved fixes, which need it), then the Secret is created and the release
# upgraded. Pass the flag on every later
# install to keep token mode; without it the release goes back to auth mode none (the Secret
# stays until uninstall deletes the namespace).
#
# KUBEPULSE_EXTRA_VALUES=FILE (optional): one more values file, applied after ci/kind-values.yaml,
# for example a scenario profile or a temporary compatibility override while images catch up with
# the chart. hack/smoke-chart.sh passes it through to its upgrade step. A values file cannot change
# the cluster: the context is pinned on every call.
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

SYSTEM_NS="kubepulse-system"
TOKEN_SECRET="kubepulse-dashboard-token"

usage() {
  printf 'usage: bash hack/install.sh install <context> [--dashboard-token]\n' >&2
  printf '       bash hack/install.sh uninstall <context>\n' >&2
  printf '       (make install CONTEXT=kind-kubepulse-default [DASHBOARD_TOKEN=1])\n' >&2
  exit 2
}

[ $# -eq 2 ] || [ $# -eq 3 ] || usage
ACTION="$1"
CTX="$2"
DASHBOARD_TOKEN=0
case "$ACTION" in install | uninstall) ;; *) usage ;; esac
if [ $# -eq 3 ]; then
  [ "$ACTION" = install ] && [ "$3" = --dashboard-token ] || usage
  DASHBOARD_TOKEN=1
fi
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
  for crd in upgradeassessments rolloutmonitors nodefacts nodereports remediationfixes; do
    k wait --for condition=Established --timeout=120s "crd/$crd.kubepulse.example.io"
  done
}

EXTRA_VALUES="${KUBEPULSE_EXTRA_VALUES:-}"
if [ -n "$EXTRA_VALUES" ]; then
  [ -f "$EXTRA_VALUES" ] || die "KUBEPULSE_EXTRA_VALUES=$EXTRA_VALUES is not a file"
  log "extra values file: $EXTRA_VALUES (after $VALUES)"
fi

helm_install() { # extra helm args...
  h upgrade --install "$RELEASE" "$CHART" \
    --values "$VALUES" \
    ${EXTRA_VALUES:+--values "$(kp_native_path "$EXTRA_VALUES")"} \
    --wait --timeout "$TIMEOUT" \
    --history-max 10 \
    "$@"
}

# Create the dashboard token Secret unless it exists. The token exists only inside the pipe from
# Python to kubectl (header of this file); kubectl prints the object name, which is discarded.
create_token_secret() {
  # A private, unpredictable file (mode 600 from umask 077) that holds only kubectl's error text, never
  # the token; removed on every exit path.
  local err
  err="$(umask 077 && mktemp "${TMPDIR:-/tmp}/kubepulse-install-token.XXXXXX")" || die "could not create a temporary file"
  # shellcheck disable=SC2064
  trap "rm -f '$err'" EXIT
  if kp_py -c '
import json, os, re, secrets, sys
token = os.environ.get("KUBEPULSE_DASHBOARD_TOKEN") or secrets.token_urlsafe(32)
if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
    sys.exit("KUBEPULSE_DASHBOARD_TOKEN must be 32 to 256 URL-safe characters")
json.dump({
    "apiVersion": "v1",
    "kind": "Secret",
    "type": "Opaque",
    "metadata": {
        "name": sys.argv[1],
        "namespace": sys.argv[2],
        "labels": {"app.kubernetes.io/part-of": "kubepulse", "app.kubernetes.io/component": "dashboard-token"},
    },
    "stringData": {"token": token},
}, sys.stdout)
' "$TOKEN_SECRET" "$SYSTEM_NS" | k create -f - >/dev/null 2>"$err"; then
    if [ -n "${KUBEPULSE_DASHBOARD_TOKEN:-}" ]; then
      log "created Secret $SYSTEM_NS/$TOKEN_SECRET (key token; from KUBEPULSE_DASHBOARD_TOKEN)"
    else
      log "created Secret $SYSTEM_NS/$TOKEN_SECRET (key token; 32 random bytes)"
    fi
  elif grep -q AlreadyExists "$err"; then
    log "Secret $SYSTEM_NS/$TOKEN_SECRET already exists: keeping its token"
  else
    log "could not create Secret $SYSTEM_NS/$TOKEN_SECRET: $(head -n 1 "$err" | cut -c1-200)"
    rm -f "$err"
    die "dashboard token Secret not created"
  fi
  rm -f "$err"
}

case "$ACTION" in
  install)
    if release_exists; then
      log "release $RELEASE exists in namespace $RELEASE_NS: upgrading"
      apply_crds
    else
      log "installing release $RELEASE (release record in namespace $RELEASE_NS; Helm installs the CRDs)"
    fi
    if [ "$DASHBOARD_TOKEN" = 1 ]; then
      if ! k get namespace "$SYSTEM_NS" >/dev/null 2>&1; then
        log "$SYSTEM_NS does not exist yet: installing once with auth mode none so the chart creates it"
        helm_install --set dashboard.auth.mode=none --set remediation.fix.enabled=false
      fi
      create_token_secret
      log "installing with dashboard.auth.mode=token (tokenSecret $TOKEN_SECRET)"
      helm_install --set dashboard.auth.mode=token --set "dashboard.auth.tokenSecret=$TOKEN_SECRET"
    else
      helm_install
    fi
    h status "$RELEASE" | sed -n '1,8p' >&2
    if [ "$DASHBOARD_TOKEN" = 1 ]; then
      log "dashboard token auth is on. This script never reads the token; to read it yourself, run:"
      log "  kubectl --context $CTX -n $SYSTEM_NS get secret $TOKEN_SECRET -o jsonpath='{.data.token}' | base64 -d"
      log "and send it as the header 'Authorization: Bearer <token>' (never in a URL)."
    fi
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
