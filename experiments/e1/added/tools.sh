#!/usr/bin/env bash
# The two added tools into bin/, linux/amd64 only, checked against the sha256 in config.yaml. Third-party programs with
# few users: run them only on a throwaway machine, against throwaway kind clusters.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
[ "$(uname -sm)" = "Linux x86_64" ] || { echo "linux/amd64 only: these tools are not run on a workstation" >&2; exit 1; }
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
mkdir -p "$ROOT/bin"
for tool in kube-upgrade-check kubepreflight; do
  read -r url sha < <(awk -v t="  $tool:" '$0 == t {on = 1; next} on && /^ *url:/ {u = $2} on && /^ *sha256:/ {print u, $2; exit}' \
    "$ROOT/experiments/e1/added/config.yaml")
  curl -q --fail --location --proto "=https" --proto-redir "=https" --retry 3 -sS -o "$TMP/$tool.tgz" "$url"
  echo "$sha  $TMP/$tool.tgz" | sha256sum -c --quiet -
  mkdir "$TMP/$tool" && tar -xzf "$TMP/$tool.tgz" -C "$TMP/$tool"
  install -m 0755 "$(find "$TMP/$tool" -type f -name "$tool" | head -1)" "$ROOT/bin/$tool"
  echo "$tool installed, sha256 as pinned"
done
