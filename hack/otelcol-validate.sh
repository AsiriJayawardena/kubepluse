#!/usr/bin/env bash
# Validate the rendered otelcol sidecar configuration with the pinned collector binary
# (collection-stack skill: "Run otelcol validate --config in CI"). Offline: helm template and
# `docker run ... validate`; no cluster access. Pulls the pinned image (about 116 MB compressed).
#
#   bash hack/otelcol-validate.sh [values-file...]   # default: every ci/*.yaml that enables otelcol
#
# Each values file is rendered, the kubepulse-otelcol ConfigMap's config.yaml is extracted, and the
# image named by agent.otelcol.image in that render runs `validate --config`. The environment
# variables the config references are set to placeholders.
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
    "$image" validate --config=/etc/otelcol/config.yaml
  checked=$((checked + 1))
done
[ "$checked" -gt 0 ] || die "no values file enables the otelcol sidecar"
printf 'otelcol-validate: %d configuration(s) valid\n' "$checked"
