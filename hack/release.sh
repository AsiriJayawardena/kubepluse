#!/usr/bin/env bash
# Build one KubePulse release: three images, the Helm chart, the CRDs, the notes and checksums.
#
#   bash hack/release.sh <version> [--no-images] [--out DIR]           # try-out: pushes nothing
#   bash hack/release.sh <version> --push --registry ghcr.io/<owner>   # .github/workflows/release.yml
#
# <version> is SemVer without a leading v, for example 0.1.0 or 0.1.0-rc.1. What is built is the
# commit at HEAD, in a temporary clone: changes that are not committed are left out, and your
# working tree is never touched. In the clone, and only there, the version replaces the development
# version in the core package and the chart, so the repository itself always says "dev".
#
# Output (default .cache/release/<version>/):
#   kubepulse-<version>.tgz         the chart; after --push it names the pushed images by digest
#   kubepulse-crds-<version>.yaml   the CRDs, to apply before an upgrade (Helm never upgrades them)
#   RELEASE-NOTES.md                the version's section of CHANGELOG.md
#   IMAGES.txt                      the image references
#   SHA256SUMS                      checksums of the files above
#
# --push refuses while
#   - CHANGELOG.md has no dated section for the version, or
#   - the CRDs still use the placeholder API group (docs/specs/crds.md: rename before publishing).
# A try-out only warns about both. No cluster is contacted.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLACEHOLDER_GROUP="kubepulse.example.io"
IMAGES=(core agent canary)

log() { printf 'release: %s\n' "$*" >&2; }
die() {
  printf 'release: ERROR: %s\n' "$*" >&2
  exit 1
}
usage() { die "usage: bash hack/release.sh <version> [--no-images] [--out DIR] [--push --registry REGISTRY]"; }

VERSION="" OUT="" REGISTRY="" PUSH=0 BUILD_IMAGES=1
while [ $# -gt 0 ]; do
  case "$1" in
    --push) PUSH=1 ;;
    --no-images) BUILD_IMAGES=0 ;;
    --registry) [ $# -ge 2 ] || usage; REGISTRY="$2"; shift ;;
    --out) [ $# -ge 2 ] || usage; OUT="$2"; shift ;;
    -*) usage ;;
    *) [ -z "$VERSION" ] || usage; VERSION="$1" ;;
  esac
  shift
done
[ -n "$VERSION" ] || usage
[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-(alpha|beta|rc)\.[0-9]+)?$ ]] ||
  die "'$VERSION' is not a version like 0.1.0 or 0.1.0-rc.1 (no leading v)"
if [ "$PUSH" -eq 1 ]; then
  [ -n "$REGISTRY" ] || die "--push needs --registry, for example ghcr.io/<owner>"
  [ "$BUILD_IMAGES" -eq 1 ] || die "--push and --no-images exclude each other"
fi
REGISTRY="${REGISTRY:-kubepulse.local}"
[[ "$REGISTRY" =~ ^[a-z0-9.:_-]+(/[a-z0-9._-]+)*$ ]] || die "registry '$REGISTRY' must be lower case, without a trailing slash"

HELM="$(command -v "$ROOT/bin/helm" || command -v "$ROOT/bin/helm.exe" || command -v helm || true)"
[ -n "$HELM" ] || die "helm not found (make tools)"
[ "$BUILD_IMAGES" -eq 0 ] || docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable (or use --no-images)"

OUT="${OUT:-$ROOT/.cache/release/$VERSION}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
[ -z "$(ls -A "$OUT")" ] || die "$OUT is not empty; delete it or choose another --out"

WORK="$(mktemp -d)"
trap 'rm -rf -- "${WORK:?}"' EXIT
SRC="$WORK/src"
git -c core.autocrlf=false clone --quiet --no-local "$ROOT" "$SRC"
git -C "$SRC" -c core.autocrlf=false checkout --quiet --detach "$(git -C "$ROOT" rev-parse HEAD)"
log "version $VERSION from commit $(git -C "$SRC" rev-parse --short HEAD)"
git -C "$ROOT" diff --quiet HEAD || log "WARNING: changes that are not committed are not part of this build"

# Gate or warn: what must be settled before anybody else gets the files.
blocker() { if [ "$PUSH" -eq 1 ]; then die "$1"; else log "WARNING: $1 (--push would refuse)"; fi; }

# The notes: everything between "## [<version>]" and the next "## " heading.
[ -f "$SRC/CHANGELOG.md" ] || die "CHANGELOG.md is not committed"
HEADING="$(grep -F "## [$VERSION]" "$SRC/CHANGELOG.md" | head -n 1 || true)"
[[ "$HEADING" =~ \]\ -\ [0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] ||
  blocker "CHANGELOG.md has no heading '## [$VERSION] - YYYY-MM-DD'"
awk -v h="## [$VERSION]" 'index($0, h) == 1 {on = 1; next} on && /^## / {exit} on' \
  "$SRC/CHANGELOG.md" >"$OUT/RELEASE-NOTES.md"
if grep -rqF "$PLACEHOLDER_GROUP" "$SRC/charts/kubepulse/crds/"; then
  blocker "the CRDs still use the placeholder API group $PLACEHOLDER_GROUP"
fi

stamp() { # file, sed expression, text that must be there afterwards
  sed "$2" "$1" >"$WORK/stamped" && cat "$WORK/stamped" >"$1"
  grep -qF -- "$3" "$1" || die "could not write the version into ${1#"$SRC"/}"
}
CHART="$SRC/charts/kubepulse"
stamp "$SRC/core/kubepulse/__init__.py" "s/^__version__ = .*/__version__ = \"$VERSION\"/" "__version__ = \"$VERSION\""
stamp "$CHART/Chart.yaml" "s/^version: .*/version: $VERSION/; s/^appVersion: .*/appVersion: \"$VERSION\"/" "appVersion: \"$VERSION\""
stamp "$CHART/values.yaml" "s#^  imageRegistry: .*#  imageRegistry: $REGISTRY#" "imageRegistry: $REGISTRY"

for name in "${IMAGES[@]}"; do printf '%s/kubepulse-%s:%s\n' "$REGISTRY" "$name" "$VERSION"; done >"$OUT/IMAGES.txt"
if [ "$BUILD_IMAGES" -eq 1 ]; then
  KP_IMAGE_REGISTRY="$REGISTRY" KP_IMAGE_TAG="$VERSION" bash "$SRC/hack/images.sh" --build-only >&2
  got="$(docker run --rm --network none --entrypoint kubepulse "$REGISTRY/kubepulse-core:$VERSION" --version | tr -d '\r')"
  [ "$got" = "kubepulse $VERSION" ] || die "the core image says '$got', expected 'kubepulse $VERSION'"
fi
if [ "$PUSH" -eq 1 ]; then
  : >"$OUT/IMAGES.txt"
  for name in "${IMAGES[@]}"; do
    ref="$REGISTRY/kubepulse-$name:$VERSION"
    log "pushing $ref"
    docker push --quiet "$ref" >/dev/null
    digest="$(docker image inspect "$ref" --format '{{range .RepoDigests}}{{println .}}{{end}}' | sed -n "s#^$REGISTRY/kubepulse-$name@##p" | head -n 1)"
    [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || die "no digest for $ref after the push"
    printf '%s@%s\n' "$ref" "$digest" >>"$OUT/IMAGES.txt"
    stamp "$CHART/values.yaml" "/^    name: kubepulse-$name\$/,/^    digest: /s#^    digest: .*#    digest: \"$digest\"#" "digest: \"$digest\""
  done
fi

"$HELM" lint --quiet "$CHART" >&2
"$HELM" package "$CHART" --destination "$OUT" >/dev/null
for crd in "$CHART"/crds/*.yaml; do
  printf -- '---\n'
  cat "$crd"
done >"$OUT/kubepulse-crds-$VERSION.yaml"
# The packaged chart must render, and name this version's images.
"$HELM" template kubepulse "$OUT/kubepulse-$VERSION.tgz" --namespace default >"$WORK/rendered.yaml"
for name in "${IMAGES[@]}"; do
  grep -qF "$REGISTRY/kubepulse-$name:$VERSION" "$WORK/rendered.yaml" || die "the chart does not use $REGISTRY/kubepulse-$name:$VERSION"
done
(cd "$OUT" && sha256sum -- *.tgz *.yaml IMAGES.txt RELEASE-NOTES.md >SHA256SUMS)
log "done: $OUT"
ls -l "$OUT" >&2
