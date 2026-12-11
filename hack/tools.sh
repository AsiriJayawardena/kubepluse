#!/usr/bin/env bash
# Install pinned developer tools into ./bin (gitignored). Idempotent: a tool whose
# pinned version is already installed is skipped.
#
#   bash hack/tools.sh            # all tools
#   bash hack/tools.sh helm kind  # a subset: helm kubeconform golangci-lint kind
#
# Every download is checked against the checksum file published with the same
# release. Versions are pinned here (AGENTS.md rule 23); bump them deliberately.
set -euo pipefail

HELM_VERSION="v3.19.2"
KUBECONFORM_VERSION="v0.6.7"
GOLANGCI_LINT_VERSION="v2.1.6"
# Node images for Kubernetes 1.23 need this kind release (kind-testbed skill, profile calico-rr-v1-23).
KIND_LEGACY_VERSION="v0.20.0"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="$ROOT/bin"
mkdir -p "$BIN"

log() { printf '[tools] %s\n' "$*" >&2; }
die() { printf '[tools] ERROR: %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Linux) OS=linux ;;
  Darwin) OS=darwin ;;
  MINGW* | MSYS* | CYGWIN*) OS=windows ;;
  *) die "unsupported OS: $(uname -s)" ;;
esac
case "$(uname -m)" in
  x86_64 | amd64) ARCH=amd64 ;;
  aarch64 | arm64) ARCH=arm64 ;;
  *) die "unsupported architecture: $(uname -m)" ;;
esac
EXE=""
[ "$OS" = windows ] && EXE=".exe"

PY=""
for p in python3 python py; do
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' </dev/null >/dev/null 2>&1; then
    PY="$p"
    break
  fi
done
[ -n "$PY" ] || die "no working Python 3.8+ interpreter (needed to unpack archives)"

CURL_OPTS=(-fsSL --retry 5 --retry-delay 5 --retry-all-errors --connect-timeout 30 --max-time 900)
# Windows curl (Schannel) fails when the certificate revocation server is unreachable.
[ "$OS" = windows ] && CURL_OPTS+=(--ssl-no-revoke)

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

fetch() { # url dest
  local attempt
  for attempt in 1 2 3; do
    log "downloading $1 (attempt $attempt)"
    rm -f "$2"
    if curl "${CURL_OPTS[@]}" -o "$2" "$1" && [ -s "$2" ]; then
      return 0
    fi
    sleep 5
  done
  die "download failed: $1"
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

verify() { # file checksums-file [name-in-checksums]
  local file="$1" sums="$2" name="${3:-$(basename "$1")}" want got
  want="$(awk -v n="$name" '$2 == n || $2 == "*"n || NF == 1 {print $1; exit}' "$sums")"
  [ -n "$want" ] || die "no checksum for $name in $(basename "$sums")"
  got="$(sha256_of "$file")"
  [ "$want" = "$got" ] || die "checksum mismatch for $name: want $want, got $got"
  log "checksum ok: $name"
}

extract() { # archive member dest
  "$PY" - "$1" "$2" "$3" <<'PYEOF'
import sys, tarfile, zipfile, shutil, os
archive, member, dest = sys.argv[1:4]
if archive.endswith(".zip"):
    with zipfile.ZipFile(archive) as z:
        name = next(n for n in z.namelist() if n == member or n.endswith("/" + member))
        with z.open(name) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
else:
    with tarfile.open(archive) as t:
        info = next(m for m in t.getmembers() if m.name == member or m.name.endswith("/" + member))
        with t.extractfile(info) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
os.chmod(dest, 0o755)
PYEOF
}

have_version() { # binary expected-substring version-args...
  local bin="$1" want="$2"
  shift 2
  [ -x "$bin" ] && "$bin" "$@" 2>/dev/null | grep -q -- "$want"
}

install_helm() {
  local dest="$BIN/helm$EXE" ext="tar.gz" archive
  have_version "$dest" "$HELM_VERSION" version --short && { log "helm $HELM_VERSION present"; return; }
  [ "$OS" = windows ] && ext="zip"
  archive="helm-$HELM_VERSION-$OS-$ARCH.$ext"
  fetch "https://get.helm.sh/$archive" "$TMP/$archive"
  fetch "https://get.helm.sh/$archive.sha256sum" "$TMP/$archive.sha256sum"
  verify "$TMP/$archive" "$TMP/$archive.sha256sum" "$archive"
  extract "$TMP/$archive" "helm$EXE" "$dest"
  log "installed $("$dest" version --short)"
}

install_kubeconform() {
  local dest="$BIN/kubeconform$EXE" ext="tar.gz" archive base
  have_version "$dest" "${KUBECONFORM_VERSION#v}" -v && { log "kubeconform $KUBECONFORM_VERSION present"; return; }
  [ "$OS" = windows ] && ext="zip"
  archive="kubeconform-$OS-$ARCH.$ext"
  base="https://github.com/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION"
  fetch "$base/$archive" "$TMP/$archive"
  fetch "$base/CHECKSUMS" "$TMP/kubeconform.CHECKSUMS"
  verify "$TMP/$archive" "$TMP/kubeconform.CHECKSUMS" "$archive"
  extract "$TMP/$archive" "kubeconform$EXE" "$dest"
  log "installed kubeconform $("$dest" -v)"
}

install_golangci_lint() {
  local dest="$BIN/golangci-lint$EXE" v="${GOLANGCI_LINT_VERSION#v}" ext="tar.gz" archive base
  have_version "$dest" "$v" version && { log "golangci-lint $GOLANGCI_LINT_VERSION present"; return; }
  [ "$OS" = windows ] && ext="zip"
  archive="golangci-lint-$v-$OS-$ARCH.$ext"
  base="https://github.com/golangci/golangci-lint/releases/download/$GOLANGCI_LINT_VERSION"
  fetch "$base/$archive" "$TMP/$archive"
  fetch "$base/golangci-lint-$v-checksums.txt" "$TMP/golangci.checksums"
  verify "$TMP/$archive" "$TMP/golangci.checksums" "$archive"
  extract "$TMP/$archive" "golangci-lint$EXE" "$dest"
  log "installed $("$dest" version | head -1)"
}

install_kind_legacy() {
  local dest="$BIN/kind-$KIND_LEGACY_VERSION$EXE" asset base
  have_version "$dest" "$KIND_LEGACY_VERSION" version && { log "kind $KIND_LEGACY_VERSION present"; return; }
  asset="kind-$OS-$ARCH"
  base="https://github.com/kubernetes-sigs/kind/releases/download/$KIND_LEGACY_VERSION"
  fetch "$base/$asset" "$TMP/$asset"
  fetch "$base/$asset.sha256sum" "$TMP/$asset.sha256sum"
  verify "$TMP/$asset" "$TMP/$asset.sha256sum" "$asset"
  cp "$TMP/$asset" "$dest"
  chmod 755 "$dest"
  log "installed $("$dest" version)"
}

tools=("$@")
[ ${#tools[@]} -gt 0 ] || tools=(helm kubeconform golangci-lint kind)
for t in "${tools[@]}"; do
  case "$t" in
    helm) install_helm ;;
    kubeconform) install_kubeconform ;;
    golangci-lint) install_golangci_lint ;;
    kind) install_kind_legacy ;;
    *) die "unknown tool: $t (helm kubeconform golangci-lint kind)" ;;
  esac
done
log "done; tools are in $BIN (the Makefile puts it on PATH)"
