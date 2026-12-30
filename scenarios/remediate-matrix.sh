#!/usr/bin/env bash
# scenarios/remediate-matrix.sh: is the judge itself right? Runs no fix and then every reference fix of the
# given scenarios through scenarios/remediate.sh, each on a fresh cluster, and compares each verdict with
# what the fix file expects. Prints one table.
# Contract: docs/specs/scenarios.md, "How a fix is judged" (Reference fixes).
#
# usage: scenarios/remediate-matrix.sh [options] <scenario>...
#
#   <scenario>        a scenario or case, by directory or id (S6). None: every scenario that can judge fixes
#   --id ID           name of the matrix (default: the UTC time). The same ID again continues it: what was
#                     measured is kept, what was not is run again
#   --only NAME       run only this fix (its file name without .json, or no-fix); can be repeated
#   --lane N          passed on: 1 to 9, one lane per matrix that runs at the same time
#   --clean-leftover  passed on: first delete a cluster that an interrupted run of this harness left behind
#   --list            print what would run, touch no cluster, exit
#
# Results: results/remediation/matrix/<ID>.jsonl and <ID>.md. A failed run never stops the matrix.
# Exit codes: 0 every verdict is as expected, 1 one is not, 3 something could not be measured, 2 refused.
set -uo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")/.." && pwd)/testbed/lib.sh"
KP_LOG_TAG=matrix
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
trap 'rc=$?; [ "$rc" -le 3 ] || exit 2' EXIT

usage() {
  sed -n '2,19p' "$KP_ROOT/scenarios/remediate-matrix.sh" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}
refuse() {
  warn "$*"
  exit 2
}

ID=""
LANE=1
ONLY=""
LIST=false
CLEAN=""
NAMES=""
while [ $# -gt 0 ]; do
  case "$1" in
    --id | --only | --lane)
      [ $# -ge 2 ] || refuse "$1 needs a value"
      case "$1" in
        --id) ID="$2" ;;
        --only) ONLY="$ONLY $2" ;;
        --lane) LANE="$2" ;;
      esac
      shift
      ;;
    --clean-leftover) CLEAN=--clean-leftover ;;
    --list) LIST=true ;;
    -h | --help) usage 0 ;;
    -*) refuse "unknown option $1 (see --help)" ;;
    *) NAMES="$NAMES
$1" ;;
  esac
  shift
done
[ -n "${KP_PY:-}" ] || refuse "no working Python 3.8+ found (tried python3, python, py)"
[ -n "$ID" ] || ID="$(date -u +%Y%m%dT%H%M%SZ)"
case "$ID" in *[!A-Za-z0-9._-]* | .* | -*) refuse "invalid --id '$ID' (letters, digits, '.', '_', '-')" ;; esac
case "$LANE" in [1-9]) ;; *) refuse "--lane must be 1 to 9, got '$LANE'" ;; esac
if [ -z "$NAMES" ]; then
  for d in "$KP_ROOT"/scenarios/*/remediate; do
    [ ! -f "$d/remediate.env" ] || NAMES="$NAMES
$(dirname "$d")"
  done
fi

# Every scenario is checked before the first cluster is made.
DIRS=""
while IFS= read -r name; do
  [ -n "$name" ] || continue
  dir="$(rem_scenario_dir "$name")" || refuse "no such scenario: $name"
  bash "$KP_ROOT/scenarios/remediate.sh" "$dir" --check >/dev/null 2>"${TMPDIR:-/tmp}/kp-matrix.$$" || {
    cat "${TMPDIR:-/tmp}/kp-matrix.$$" >&2
    rm -f "${TMPDIR:-/tmp}/kp-matrix.$$"
    refuse "$name cannot be judged"
  }
  rm -f "${TMPDIR:-/tmp}/kp-matrix.$$"
  DIRS="$DIRS
$dir"
done <<EOF
$NAMES
EOF

wanted() { # NAME: is this run asked for?
  [ -n "$ONLY" ] || return 0
  case "$ONLY " in *" $1 "*) return 0 ;; *) return 1 ;; esac
}
# The runs, one per line: directory, tab, fix file or "-".
PLAN=""
while IFS= read -r dir; do
  [ -n "$dir" ] || continue
  ! wanted no-fix || PLAN="$PLAN
$dir	-"
  for f in "$dir"/fixes/*.json; do
    [ -f "$f" ] || continue # a problem that no change repairs may have no reference fix
    ! wanted "$(basename "$f" .json)" || PLAN="$PLAN
$dir	$f"
  done
done <<EOF
$DIRS
EOF
[ -n "$PLAN" ] || refuse "nothing to run (--only:$ONLY)"
if [ "$LIST" = true ]; then
  printf '%s\n' "$PLAN" | while IFS='	' read -r dir f; do
    [ -z "$dir" ] || printf '%s\t%s\n' "$(basename "$dir")" "$([ "$f" = - ] && echo no-fix || basename "$f" .json)"
  done
  exit 0
fi

OUT_DIR="$KP_ROOT/results/remediation/matrix"
ROWS="$OUT_DIR/$ID.jsonl"
mkdir -p "$OUT_DIR" || refuse "cannot create $OUT_DIR"
touch "$ROWS"

STOP=false
trap 'STOP=true' INT TERM
while IFS='	' read -r dir f <&3; do
  [ -n "$dir" ] || continue
  [ "$STOP" = false ] || break
  slug="$(basename "$dir")"
  scenario="$(sed -n 's/^SCENARIO_ID=//p' "$dir/scenario.env" | tr -d '"\r' | head -n 1)"
  if [ "$f" = - ]; then name=no-fix; else name="$(basename "$f" .json)"; fi
  if rem_tool measured "$ROWS" --scenario "$scenario" --fix-name "$name"; then
    log "$slug, $name: measured before, kept"
    continue
  fi
  n=1
  while [ -e "$KP_ROOT/results/remediation/$slug/$ID-$name-$n" ]; do n=$((n + 1)); done
  run_id="$ID-$name-$n"
  log "$slug, $name: run $run_id"
  if [ "$f" = - ]; then set -- "$dir" --no-fix; else set -- "$dir" "$f"; fi
  # shellcheck disable=SC2086 # CLEAN is one option or nothing
  bash "$KP_ROOT/scenarios/remediate.sh" "$@" --run-id "$run_id" --lane "$LANE" $CLEAN </dev/null
  rc=$?
  if [ "$f" = - ]; then
    set -- --no-fix-code "$(sed -n 's/^REM_NO_FIX_CODE=//p' "$dir/remediate/remediate.env" | tr -d '"\r')"
  else
    set -- --fix "$f"
  fi
  rem_tool expected "$KP_ROOT/results/remediation/$slug/$run_id" "$@" --scenario "$scenario" --exit-code "$rc" >>"$ROWS"
done 3<<EOF
$PLAN
EOF
trap - INT TERM

rem_tool table "$ROWS" | tr -d '\r' >"$OUT_DIR/$ID.md"
cat "$OUT_DIR/$ID.md"
log "table: ${OUT_DIR#"$KP_ROOT"/}/$ID.md; continue with --id $ID"
[ "$STOP" = false ] || warn "stopped before the end"
rem_tool tally "$ROWS" --runs "$(printf '%s\n' "$PLAN" | grep -c .)"
