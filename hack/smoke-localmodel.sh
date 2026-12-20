#!/usr/bin/env bash
# Opt-in smoke test of the in-cluster model (remediation.localModel) on a SANDBOX kind cluster.
# NOT part of CI and NOT run by `make test`: it pulls a 316 MB image and downloads a 1.1 GB model.
#
#   bash hack/smoke-localmodel.sh kind-kubepulse-default
#   KUBEPULSE_DASHBOARD_TOKEN=... bash hack/smoke-localmodel.sh kind-kubepulse-default   # also steps 4 and 5
#   KUBEPULSE_LLM_CONTEXT_SIZE=12288 KUBEPULSE_PROVIDER_TIMEOUT_SECONDS=300 bash hack/smoke-localmodel.sh <ctx>   # measuring
#
# Needs: the KubePulse images already loaded (`make images CONTEXT=<ctx>`), a cluster that can reach
# ghcr.io (image) and huggingface.co (model), roughly 2 GB of free disk in the kind node and 3 GB of RAM.
#
# 1. Installs (helm upgrade --install, through hack/install.sh) with remediation.localModel.enabled=true
#    on top of ci/kind-values.yaml, with dashboard token auth. install.sh creates the token Secret
#    without printing it. This script never reads any Secret.
# 2. Waits for the model download (init container: SHA-256 verified) and for llama.cpp /health.
# 3. Checks the server refuses a request without its key (401 or 403) and that core is ready.
# 4. With KUBEPULSE_DASHBOARD_TOKEN set: starts "Suggest a fix" on the first open finding through the
#    API, waits for the job and checks it reached a final state. The token is the dashboard token:
#    read it yourself and export it (the command is printed below). It goes to curl on stdin, never in
#    an argument, and is never printed.
# 5. Checks the audit log has a provider call whose model is the preset's alias (qwen2.5-1.5b-instruct).
#
# Measure while it runs and record the numbers in the chart README (In-cluster model):
#   kubectl --context <ctx> -n kubepulse-system top pod -l app.kubernetes.io/component=llm
#
# Safety (AGENTS.md, Cluster safety): the context is required, must match .claude/sandbox-contexts
# (testbed/lib.sh require_sandbox_context) and is pinned on every kubectl and helm call.
#
# Exit codes: 0 all checks passed, 1 a check failed, 2 steps 1 to 3 passed but no token was given.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$ROOT/testbed/lib.sh"
[ -f "$LIB" ] || {
  printf 'smoke-localmodel.sh: ERROR: %s not found; refusing to run without the sandbox check\n' "$LIB" >&2
  exit 1
}
# shellcheck source=../testbed/lib.sh
. "$LIB"
# shellcheck disable=SC2034  # read by log() in lib.sh
KP_LOG_TAG=smoke-localmodel

if [ $# -ne 1 ] || [ -z "$1" ]; then
  die "usage: bash hack/smoke-localmodel.sh <context>"
fi
CTX="$1"
require_sandbox_context "$CTX"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBEASUSER HELM_KUBEASGROUPS \
  HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME HELM_NAMESPACE
require_cmd helm
require_cmd kubectl
require_cmd curl

NS="kubepulse-system"
EXPECT_MODEL="${KUBEPULSE_EXPECT_MODEL:-qwen2.5-1.5b-instruct}"
DOWNLOAD_TIMEOUT="${KUBEPULSE_LLM_TIMEOUT:-1800s}"
JOB_TIMEOUT="${KUBEPULSE_JOB_TIMEOUT:-900}"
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
pids=()
cleanup() {
  local p
  for p in "${pids[@]:-}"; do
    if [ -n "$p" ]; then kill "$p" 2>/dev/null || true; fi
  done
  rm -rf "$TMP"
}
trap cleanup EXIT

port_free() { ! (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
free_port() { # first free local port from $1 upward
  local p
  for p in $(seq "$1" "$(($1 + 19))"); do
    if port_free "$p"; then
      printf '%s\n' "$p"
      return 0
    fi
  done
  die "no free local port from $1; set KUBEPULSE_SMOKE_PORT_BASE"
}
forward() { # service port -> prints the local port; the forward stops on exit
  local svc="$1" remote="$2" local_port
  local_port="$(free_port "${KUBEPULSE_SMOKE_PORT_BASE:-18100}")"
  k -n "$NS" port-forward "svc/$svc" "$local_port:$remote" >/dev/null 2>&1 &
  pids+=("$!")
  sleep 2
  printf '%s\n' "$local_port"
}
http_code() { # curl args... -> the HTTP status code, 000 on a transport error
  curl -sS -o /dev/null -w '%{http_code}' --max-time 30 "$@" 2>/dev/null || printf '000'
}

# ------------------------------------------------------------------ 1. install with the model on
log "1. install with remediation.localModel.enabled=true (context $CTX)"
# Optional, for measuring: KUBEPULSE_LLM_CONTEXT_SIZE sets remediation.localModel.contextSize and
# KUBEPULSE_PROVIDER_TIMEOUT_SECONDS sets remediation.localModel.timeoutSeconds (the chart renders it
# as core's provider timeout; setting remediation.provider.timeoutSeconds is a render error). Digits only, so
# nothing else can reach the values file.
LLM_CONTEXT_SIZE="${KUBEPULSE_LLM_CONTEXT_SIZE:-}"
PROVIDER_TIMEOUT="${KUBEPULSE_PROVIDER_TIMEOUT_SECONDS:-}"
case "$LLM_CONTEXT_SIZE" in *[!0-9]*) die "KUBEPULSE_LLM_CONTEXT_SIZE must be digits" ;; esac
case "$PROVIDER_TIMEOUT" in *[!0-9]*) die "KUBEPULSE_PROVIDER_TIMEOUT_SECONDS must be digits" ;; esac
{
  printf 'remediation:\n  localModel:\n    enabled: true\n'
  if [ -n "$LLM_CONTEXT_SIZE" ]; then printf '    contextSize: %s\n' "$LLM_CONTEXT_SIZE"; fi
  if [ -n "$PROVIDER_TIMEOUT" ]; then printf '    timeoutSeconds: %s\n' "$PROVIDER_TIMEOUT"; fi
} >"$TMP/localmodel-values.yaml"
log "values: context size ${LLM_CONTEXT_SIZE:-chart default}, provider timeout ${PROVIDER_TIMEOUT:-chart default}"
KUBEPULSE_EXTRA_VALUES="$TMP/localmodel-values.yaml" bash "$ROOT/hack/install.sh" install "$CTX" --dashboard-token ||
  die "hack/install.sh failed"

# ------------------------------------------------------------------ 2. download and health
log "2. model download (init container fetch-model) and llama.cpp /health, up to $DOWNLOAD_TIMEOUT"
if k -n "$NS" rollout status deploy/kubepulse-llm --timeout="$DOWNLOAD_TIMEOUT"; then
  ok "kubepulse-llm Deployment available"
else
  bad "kubepulse-llm Deployment not available in $DOWNLOAD_TIMEOUT"
  k -n "$NS" logs deploy/kubepulse-llm -c fetch-model --tail=20 2>&1 || true
  k -n "$NS" get pods -l app.kubernetes.io/component=llm 2>&1 || true
  exit 1
fi
model_verified() {
  k -n "$NS" logs deploy/kubepulse-llm -c fetch-model | grep -Eq 'downloaded and verified|nothing to download'
}
check "init container verified the model (log says downloaded and verified, or present)" model_verified
# The chart sets the UID, so reading it back only proves the render. What the check needs is that the
# server container (the pod's only regular container) actually started under it: ready, no restarts.
llm_pod_field() { # jsonpath under .items[0] of the llm pod
  k -n "$NS" get pod -l app.kubernetes.io/component=llm -o jsonpath="{.items[0].$1}" 2>/dev/null || true
}
llm_uid="$(llm_pod_field 'spec.securityContext.runAsUser')"
llm_ready="$(llm_pod_field 'status.containerStatuses[0].ready')"
llm_restarts="$(llm_pod_field 'status.containerStatuses[0].restartCount')"
llm_started_non_root() { [ "$llm_uid" = 65532 ] && [ "$llm_ready" = true ] && [ "$llm_restarts" = 0 ]; }
check "the server started as UID 65532: ready, 0 restarts (non-root start, UNVERIFIED until now)" llm_started_non_root
llm_port="$(forward kubepulse-llm 8080)"
health_ok() { test "$(http_code "http://127.0.0.1:$llm_port/health")" = 200; }
check "llama.cpp /health returns 200 (within 300 s)" wait_until 300 5 health_ok
code="$(http_code -X POST -H 'Content-Type: application/json' \
  -d '{"model":"x","messages":[{"role":"user","content":"hi"}],"max_tokens":1}' \
  "http://127.0.0.1:$llm_port/v1/chat/completions")"
case "$code" in
  401 | 403) ok "the server refuses a request without its key (HTTP $code)" ;;
  *) bad "a request without a key got HTTP $code, expected 401 or 403" ;;
esac

# ------------------------------------------------------------------ 3. core
log "3. core"
check "core Deployment available" k -n "$NS" rollout status deploy/kubepulse-core --timeout=300s
core_port="$(forward kubepulse-core 8080)"
readyz_ok() { test "$(http_code "http://127.0.0.1:$core_port/readyz")" = 200; }
check "core /readyz returns 200 (within 180 s)" wait_until 180 3 readyz_ok
core_cfg_url="$(k -n "$NS" get configmap kubepulse-core-config -o jsonpath='{.data.config\.yaml}' 2>/dev/null | grep -E '^ +baseUrl:' | head -n 1 | tr -d ' \r' || true)"
check "core's provider points at the in-cluster server" \
  test "$core_cfg_url" = "baseUrl:http://kubepulse-llm.kubepulse-system.svc:8080/v1"

# ------------------------------------------------------------------ 4. suggest a fix (needs the token)
if [ -z "${KUBEPULSE_DASHBOARD_TOKEN:-}" ]; then
  cat >&2 <<EOF

Steps 4 and 5 (Suggest a fix, audit check) need the dashboard token, which this script never reads.
Read it yourself and run the script again:

  export KUBEPULSE_DASHBOARD_TOKEN="\$(kubectl --context $CTX -n $NS get secret kubepulse-dashboard-token -o jsonpath='{.data.token}' | base64 -d)"
  bash hack/smoke-localmodel.sh $CTX

(or open the dashboard through port-forward, sign in with the token and press "Suggest a fix" on a
finding; then check the audit view for model $EXPECT_MODEL).
EOF
  [ "$failures" -eq 0 ] || exit 1
  log "steps 1 to 3 passed; steps 4 and 5 skipped (no token)"
  exit 2
fi

log "4. Suggest a fix through the API (the token goes to curl on stdin)"
api() { # method path [json-body] -> body on stdout; HTTP status on the last line
  local method="$1" path="$2" body="${3:-}"
  if [ -n "$body" ]; then
    printf 'header = "Authorization: Bearer %s"\n' "$KUBEPULSE_DASHBOARD_TOKEN" |
      curl -sS --max-time 60 -K - -X "$method" -H 'Content-Type: application/json' -d "$body" \
        -w '\n%{http_code}' "http://127.0.0.1:$core_port$path"
  else
    printf 'header = "Authorization: Bearer %s"\n' "$KUBEPULSE_DASHBOARD_TOKEN" |
      curl -sS --max-time 60 -K - -X "$method" -w '\n%{http_code}' "http://127.0.0.1:$core_port$path"
  fi
}
finding_id="$(api GET '/api/v1/findings?status=open' | sed '$d' | kp_py -c \
  'import json,sys; items=json.load(sys.stdin).get("items") or []; print(items[0]["id"] if items else "")' 2>/dev/null | tr -d '\r' || true)"
if [ -z "$finding_id" ]; then
  bad "no open finding to ask about: run an assessment first (for example a PDB that blocks drains) and retry"
  exit 1
fi
ok "using finding $finding_id"
resp="$(api POST "/api/v1/findings/$finding_id/remediations" '{"grounded": true}')"
status="$(printf '%s\n' "$resp" | tail -n 1 | tr -d '\r')"
job_id="$(printf '%s\n' "$resp" | sed '$d' | kp_py -c 'import json,sys; print(json.load(sys.stdin).get("id",""))' 2>/dev/null | tr -d '\r' || true)"
if [ "$status" != 202 ] || [ -z "$job_id" ]; then
  bad "POST remediation answered HTTP $status (expected 202)"
  exit 1
fi
ok "job $job_id accepted"
job_state() {
  api GET "/api/v1/remediations/$job_id" | sed '$d' | kp_py -c 'import json,sys; print(json.load(sys.stdin).get("state",""))' 2>/dev/null | tr -d '\r'
}
job_done() { case "$(job_state)" in completed | failed) return 0 ;; *) return 1 ;; esac; }
log "waiting up to ${JOB_TIMEOUT}s for the job (CPU inference is slow; the first request also warms the model)"
if wait_until "$JOB_TIMEOUT" 10 job_done; then
  state="$(job_state)"
  if [ "$state" = completed ]; then ok "the job completed (validation may still report problems: check the suggestion)"; else bad "the job failed (state $state)"; fi
else
  bad "the job did not finish in ${JOB_TIMEOUT}s"
fi

# ------------------------------------------------------------------ 5. audit
log "5. audit: a provider call by model $EXPECT_MODEL"
audit_has_model() {
  api GET '/api/v1/audit?type=provider_call' | sed '$d' | EXPECT="$EXPECT_MODEL" kp_py -c '
import json, os, sys
items = json.load(sys.stdin).get("items") or []
sys.exit(0 if any((i.get("provider_call") or {}).get("model") == os.environ["EXPECT"] for i in items) else 1)
'
}
check "the audit log has a provider call with model $EXPECT_MODEL" audit_has_model

if [ "$failures" -eq 0 ]; then
  log "all checks passed"
  log "now record memory, CPU and latency in the chart README: kubectl --context $CTX -n $NS top pod"
else
  log "$failures check(s) failed"
  exit 1
fi
