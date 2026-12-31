#!/usr/bin/env bash
# testbed/llm-stub/up.sh <context>: deploy the stand-in OpenAI-compatible provider
# (testbed/llm-stub/server.py) into a sandbox kind cluster, namespace kp-llm-stub.
# KP_STUB_PICK (optional): which change it picks when KubePulse asks for the pick of a fix (server.py).
# It is not a model: see server.py. Remove it with: kubectl --context <context> delete ns kp-llm-stub
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$HERE/../lib.sh"
# shellcheck disable=SC2034  # read by log() in lib.sh
KP_LOG_TAG=llm-stub

[ $# -eq 1 ] || die "usage: testbed/llm-stub/up.sh <context>   (example: kind-kubepulse-default)"
KCTX="$1"
require_sandbox_context "$KCTX"
require_cmd kubectl

kc create namespace kp-llm-stub --dry-run=client -o yaml | kc apply -f -
kc -n kp-llm-stub create configmap kp-llm-stub --from-file=server.py="$(kp_native_path "$HERE/server.py")" \
  --dry-run=client -o yaml | kc apply -f -
kc apply -f "$(kp_native_path "$HERE/llm-stub.yaml")"
kc -n kp-llm-stub set env deployment/kp-llm-stub "KP_STUB_PICK=${KP_STUB_PICK:-}" >/dev/null
# A changed server.py only reaches the pod on restart.
kc -n kp-llm-stub rollout restart deployment/kp-llm-stub
kc -n kp-llm-stub rollout status deployment/kp-llm-stub --timeout=180s
log "stand-in provider ready at http://kp-llm-stub.kp-llm-stub.svc:8080/v1 (model kubepulse-llm-stub-not-a-model)"
log "point KubePulse at it: KUBEPULSE_EXTRA_VALUES=testbed/llm-stub/values.yaml bash hack/install.sh install $KCTX --dashboard-token"
