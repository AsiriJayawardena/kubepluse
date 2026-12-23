#!/usr/bin/env bash
# Validate the rendered otelcol sidecar configuration with the pinned collector binary
# (collection-stack skill: "Run otelcol validate --config in CI"). Offline: helm template and
# `docker run ... validate`; no cluster access. Pulls the pinned image (about 116 MB compressed).
#
#   bash hack/otelcol-validate.sh [values-file...]   # default: every ci/*.yaml that enables otelcol
#
# Each values file is rendered, the kubepulse-otelcol ConfigMap's config.yaml is extracted, and the
# image named by agent.otelcol.image in that render runs `validate --config`. The environment
# variables the config references are set to placeholders. `validate` builds every receiver and
# resolves `${file:}` references, so the files the pod provides at start are mounted as placeholders
# too: the remote-write address the store-endpoint init container writes (agent-protocol.md,
# "Remote-write address"), the ServiceAccount token, CA and namespace the kubelet_stats receiver
# reads, and the kubelet CA. None of them is a real credential; openssl makes a throwaway CA.
#
# Written for Linux (CI). On Windows Git Bash, MSYS rewrites the docker -v paths: run it as
#   MSYS_NO_PATHCONV=1 TMPDIR="C:/some/dir" bash hack/otelcol-validate.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
CHART="charts/kubepulse"

die() {
  printf 'otelcol-validate: ERROR: %s\n' "$*" >&2
  exit 1
}
command -v docker >/dev/null 2>&1 || die "docker is required"
HELM="$ROOT/bin/helm"
[ -x "$HELM" ] || HELM="$(command -v helm)" || die "helm not found in bin/ or PATH"
PY=""
for p in python3 python; do
  if "$p" -c 'import yaml' >/dev/null 2>&1; then PY="$p"; break; fi
done
[ -n "$PY" ] || die "need Python 3 with PyYAML"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export KUBECONFIG="$TMP/kubeconfig"
: >"$KUBECONFIG"

# Placeholders for the files the sidecar reads at start (see the header).
command -v openssl >/dev/null 2>&1 || die "openssl is required (it makes a placeholder CA)"
printf '%s' "http://10.96.0.100:8428/api/v1/write" >"$TMP/remote-write-url"
mkdir -p "$TMP/sa"
# MSYS_NO_PATHCONV: Git Bash would otherwise turn "/CN=validate" into a Windows path.
MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=validate \
  -keyout "$TMP/ca.key" -out "$TMP/ca.crt" >/dev/null 2>"$TMP/openssl.err" ||
  die "openssl could not make a placeholder CA: $(head -n 3 "$TMP/openssl.err")"
cp "$TMP/ca.crt" "$TMP/sa/ca.crt"
printf '%s' placeholder-token >"$TMP/sa/token"
printf '%s' kubepulse-agent >"$TMP/sa/namespace"
chmod 0755 "$TMP/sa"
chmod 0644 "$TMP/remote-write-url" "$TMP/ca.crt" "$TMP/sa/ca.crt" "$TMP/sa/token" "$TMP/sa/namespace"

if [ $# -eq 0 ]; then
  set -- "$CHART"/ci/*.yaml
fi

checked=0
for values in "$@"; do
  "$HELM" template kubepulse "$CHART" --namespace default -f "$values" >"$TMP/render.yaml"
  # Writes config.yaml and prints the otelcol image; prints nothing when the sidecar is off.
  image="$("$PY" -I -c '
import sys, yaml
cfg = image = None
for d in yaml.safe_load_all(open(sys.argv[1], encoding="utf-8")):
    if not d:
        continue
    if d.get("kind") == "ConfigMap" and d["metadata"]["name"] == "kubepulse-otelcol":
        cfg = d["data"]["config.yaml"]
    if d.get("kind") == "DaemonSet" and d["metadata"]["name"] == "kubepulse-agent":
        for c in d["spec"]["template"]["spec"]["containers"]:
            if c["name"] == "otelcol":
                image = c["image"]
if cfg and image:
    open(sys.argv[2], "w", encoding="utf-8").write(cfg)
    print(image)
' "$TMP/render.yaml" "$TMP/config.yaml")"
  if [ -z "$image" ]; then
    printf 'otelcol-validate: %s: sidecar disabled, skipped\n' "$values"
    continue
  fi
  printf 'otelcol-validate: %s with %s\n' "$values" "$image"
  docker run --rm --network none \
    -e NODE_NAME=validate-node -e HOST_IP=127.0.0.1 -e POD_IP=127.0.0.1 \
    -v "$TMP/config.yaml:/etc/otelcol/config.yaml:ro" \
    -v "$TMP/remote-write-url:/run/kubepulse/otelcol/remote-write-url:ro" \
    -v "$TMP/sa:/var/run/secrets/kubernetes.io/serviceaccount:ro" \
    -v "$TMP/ca.crt:/etc/kubepulse/kubelet-ca/ca.crt:ro" \
    "$image" validate --config=/etc/otelcol/config.yaml
  checked=$((checked + 1))
done
[ "$checked" -gt 0 ] || die "no values file enables the otelcol sidecar"
printf 'otelcol-validate: %d configuration(s) valid\n' "$checked"
