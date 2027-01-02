#!/usr/bin/env bash
# Build and check the SCSE 2027 paper (scse-paper skill).
#
#   bash hack/paper.sh draft    # anonymous draft: placeholders show in grey, problems are warnings
#   bash hack/paper.sh submit   # anonymous submission: fails on any placeholder, more than 6 pages,
#                               # undefined references, overfull boxes > 1 pt, a long abstract,
#                               # too many keywords, UNVERIFIED references or the git identity
#   bash hack/paper.sh named    # a draft with the author's details (paper/author.tex), in build-named/:
#                               # to look at the camera-ready title, never to submit for review
#   bash hack/paper.sh draft short    # the 6-page version, paper/short/main.tex (also: submit, named)
#
# Uses latexmk when it is installed (TeX Live or MiKTeX). Otherwise it runs latexmk in the pinned
# TeX Live image through Docker (KUBEPULSE_TEXLIVE_IMAGE overrides the image). Output:
# paper/build/main.pdf, or paper/short/build/main.pdf. No cluster access.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../testbed/lib.sh
. "$ROOT/testbed/lib.sh"
# shellcheck disable=SC2034  # read by log() in lib.sh
KP_LOG_TAG=paper

MODE="${1:-draft}"
VERSION="${2:-long}"
case "$MODE" in draft | submit | named) ;; *) die "usage: bash hack/paper.sh draft|submit|named [short]" ;; esac

# Both versions are built from paper/, so they share tables, generated numbers, figures and refs.bib.
PAPER="$ROOT/paper"
case "$VERSION" in
  long) MAIN=main.tex OUT=build UP=.. CHECK=paper ;;
  short) MAIN=short/main.tex OUT=short/build UP=../.. CHECK=paper/short ;;
  *) die "usage: bash hack/paper.sh draft|submit|named [short]" ;;
esac
# The PDF with the author's name gets its own folder, so it cannot replace the anonymous one.
if [ "$MODE" = named ]; then OUT="$OUT-named"; fi
TEXLIVE_IMAGE="${KUBEPULSE_TEXLIVE_IMAGE:-texlive/texlive:latest-medium}"

# The mode file main.tex reads (\InputIfFileExists{build-mode.tex}); generated, not committed.
case "$MODE" in
  draft) printf '%s\n' '\anonymoustrue' '\submissionfalse' >"$PAPER/build-mode.tex" ;;
  submit) printf '%s\n' '\anonymoustrue' '\submissiontrue' >"$PAPER/build-mode.tex" ;;
  named)
    printf '%s\n' '\anonymousfalse' '\submissionfalse' >"$PAPER/build-mode.tex"
    # Whatever happens to this build, the next one without this script is anonymous again.
    trap 'printf "%s\n" "\\anonymoustrue" "\\submissionfalse" >"$PAPER/build-mode.tex"' EXIT
    ;;
esac

LATEXMK=(latexmk -pdf -interaction=nonstopmode -halt-on-error -file-line-error -outdir="$OUT" "$MAIN")
PDFLATEX=(pdflatex -interaction=nonstopmode -halt-on-error -file-line-error -output-directory="$OUT" "$MAIN")
# The classic sequence, for MiKTeX without Perl (its latexmk needs Perl): pdflatex, bibtex, then
# pdflatex twice so citations and cross-references settle. bibtex runs inside the build folder and
# finds refs.bib and IEEEtran.bst in paper/ through BIBINPUTS and BSTINPUTS.
classic_build() {
  mkdir -p "$OUT" &&
    "${PDFLATEX[@]}" &&
    (cd "$OUT" && BIBINPUTS="$UP;" BSTINPUTS="$UP;" bibtex main) &&
    "${PDFLATEX[@]}" &&
    "${PDFLATEX[@]}"
}
mkdir -p "$PAPER/$OUT"
log "building paper/$OUT/main.pdf ($MODE)"
status=0
if command -v latexmk >/dev/null 2>&1 && latexmk -v >/dev/null 2>&1; then
  (cd "$PAPER" && "${LATEXMK[@]}") >"$PAPER/build-latexmk.out" 2>&1 || status=$?
elif command -v pdflatex >/dev/null 2>&1 && command -v bibtex >/dev/null 2>&1; then
  log "latexmk not usable; running pdflatex and bibtex directly"
  (cd "$PAPER" && classic_build) >"$PAPER/build-latexmk.out" 2>&1 || status=$?
else
  require_cmd docker
  host_dir="$PAPER"
  if command -v cygpath >/dev/null 2>&1; then host_dir="$(cygpath -w "$PAPER")"; fi
  log "latexmk not installed; using $TEXLIVE_IMAGE through Docker"
  MSYS_NO_PATHCONV=1 docker run --rm -v "$host_dir:/work" -w /work "$TEXLIVE_IMAGE" \
    "${LATEXMK[@]}" >"$PAPER/build-latexmk.out" 2>&1 || status=$?
fi

if [ "$status" -ne 0 ]; then
  log "LaTeX build failed (exit $status). First errors from paper/$OUT/main.log:"
  if [ -f "$PAPER/$OUT/main.log" ]; then
    grep -E '^(\./|[^ ]+\.tex:[0-9]+:|!)' "$PAPER/$OUT/main.log" | head -12 >&2 || true
  else
    tail -20 "$PAPER/build-latexmk.out" >&2 || true
  fi
  if [ "$MODE" = submit ]; then
    log "in submit mode a placeholder (\\authorwrites) left in the paper fails the build on purpose"
  fi
  exit 1
fi

if [ "$MODE" = named ]; then
  log "PDF with the author's name: paper/$OUT/main.pdf (not for the double-blind review)"
  exit 0
fi
# Relative paths: Git Bash does not turn /c/... into a Windows path for every python.
(cd "$ROOT" && kp_py hack/paper_check.py --paper "$CHECK" --mode "$MODE")
log "PDF: paper/$OUT/main.pdf"
