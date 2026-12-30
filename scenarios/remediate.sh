#!/usr/bin/env bash
# scenarios/remediate.sh: does this fix really work? Applies one fix in a throwaway kind cluster, makes the
# scenario's change, and lets scripts decide whether the cluster survived. KubePulse has no say in it.
# Contract: docs/specs/scenarios.md, "How a fix is judged". Run files: docs/specs/data-formats.md section 7,
# "Remediation runs" (results/remediation/<slug>/<run-id>/).
#
# usage: scenarios/remediate.sh <scenario> <fix.json> [options]
#        scenarios/remediate.sh <scenario> --no-fix [options]
#
#   <scenario>        a scenario directory, or its id (S6)
#   --no-fix          the same timeline without a fix: the scenario must break
#   --keep-cluster    skip the cleanup, to investigate a run (then delete the cluster yourself)
#   --run-id ID       run directory name (default <UTC timestamp>-<fix name, or no-fix>)
#   --lane N          1 to 9 (default 1). Each lane has clusters of its own, so lanes can run side by side
#   --clean-leftover  first delete a cluster that an interrupted run of this harness left behind
#   --check           validate the scenario's hooks and reference fixes, touch no cluster, exit
#
# Exit codes: 0 the fix is right (with --no-fix: the scenario breaks, as it must), 1 it is not, 3 something
# could not be measured (run it again), 2 refused before anything was created.
#
# The run uses a kubeconfig of its own, which knows only the run's clusters.
set -uo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")/.." && pwd)/testbed/lib.sh"
KP_LOG_TAG=remediate
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"

# Limits and waits that are the same for every scenario, in seconds. A scenario's own are in its
# remediate/remediate.env. Every run records the values it used (run.json).
SETUP_LIMIT_S=2400    # setup.sh: cluster, CNI, workload
FAULT_LIMIT_S=1200    # fault.sh or inject.sh
CHECK_LIMIT_S=90      # one check.sh
CLEANUP_LIMIT_S=600   # cleanup.sh
BASELINE_HOLD_S=10    # the check must pass this long before anything is changed,
BASELINE_WAIT_S=180   # and start doing so within this
SETTLE_WAIT_S=180     # after the fix: the cluster must have settled within this
END_WAIT_S=120        # at the end: everything must be back within this
SAMPLE_GAP_S=5        # between the three reads of a recorded state
RETRY_S=5             # between attempts when the API server does not answer
MAX_GAP_S=60          # a longer pause between two checks is never counted as healthy
MAX_ERRORS=5          # checks in a row that could not be made: not measured

# Until the run directory exists, every failure is a refusal: exit 2, nothing was created.
trap 'rc=$?; [ "$rc" -eq 0 ] || exit 2' EXIT

usage() {
  sed -n '2,21p' "$KP_ROOT/scenarios/remediate.sh" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}

# ------------------------------------------------------------------ arguments
SCN_ARG=""
FIX_ARG=""
NO_FIX=false
KEEP=false
RUN_ID=""
LANE=1
CLEAN_LEFTOVER=false
CHECK_ONLY=false
while [ $# -gt 0 ]; do
  case "$1" in
    --no-fix) NO_FIX=true ;;
    --keep-cluster) KEEP=true ;;
    --clean-leftover) CLEAN_LEFTOVER=true ;;
    --check) CHECK_ONLY=true ;;
    --run-id | --lane)
      [ $# -ge 2 ] || die "$1 needs a value"
      if [ "$1" = --lane ]; then LANE="$2"; else RUN_ID="$2"; fi
      shift
      ;;
    --run-id=*) RUN_ID="${1#--run-id=}" ;;
    --lane=*) LANE="${1#--lane=}" ;;
    -h | --help) usage 0 ;;
    -*) die "unknown option $1 (see --help)" ;;
    *)
      if [ -z "$SCN_ARG" ]; then
        SCN_ARG="$1"
      elif [ -z "$FIX_ARG" ]; then
        FIX_ARG="$1"
      else
        die "one scenario and one fix file, got also '$1'"
      fi
      ;;
  esac
  shift
done
[ -n "$SCN_ARG" ] || usage 2
[ -n "${KP_PY:-}" ] || die "no working Python 3.8+ found (tried python3, python, py)"
SCN_DIR="$(rem_scenario_dir "$SCN_ARG")" || die "no such scenario: $SCN_ARG"
SLUG="$(basename "$SCN_DIR")"
HOOKS="$SCN_DIR/remediate"
case "$SLUG" in _*) die "$SLUG is a template" ;; esac
case "$LANE" in [1-9]) ;; *) die "--lane must be 1 to 9, got '$LANE'" ;; esac
case "$RUN_ID" in *[!A-Za-z0-9._-]* | .* | -*) die "invalid --run-id '$RUN_ID' (letters, digits, '.', '_', '-')" ;; esac
if [ "$CHECK_ONLY" = false ]; then
  if [ -z "$FIX_ARG" ] && [ "$NO_FIX" = false ]; then die "give a fix file, or --no-fix"; fi
  if [ -n "$FIX_ARG" ] && [ ! -f "$FIX_ARG" ]; then die "no such fix file: $FIX_ARG"; fi
fi

# ------------------------------------------------------------------ the scenario's hooks
missing=""
# A problem that no change repairs says REM_RIGHT_FIX=none, and has no right.json.
right=fixes/right.json
if grep -Eqx 'REM_RIGHT_FIX=none' "$HOOKS/remediate.env" 2>/dev/null; then right=""; fi
for f in scenario.env setup.sh inject.sh verify.sh remediate/remediate.env remediate/check.sh $right; do
  [ -f "$SCN_DIR/$f" ] || missing="$missing $f"
done
[ -z "$missing" ] || die "$SLUG cannot judge fixes; missing:$missing"
for f in "$HOOKS"/*.sh; do
  bash -n "$f" || die "$SLUG: remediate/${f##*/} has syntax errors"
done
# shellcheck source=/dev/null
. "$SCN_DIR/scenario.env"
# shellcheck source=/dev/null
. "$HOOKS/remediate.env"
case "${REM_TIMELINE:-}" in before_fault | after_fault | file) ;; *) die "$SLUG/remediate.env: REM_TIMELINE must be before_fault, after_fault or file" ;; esac
case "${REM_MODE:-}" in steady | recover) ;; *) die "$SLUG/remediate.env: REM_MODE must be steady or recover" ;; esac
REM_POLL_S="${REM_POLL_S:-5}"
for v in REM_HOLD_S REM_RECOVERY_S REM_SETTLE_HOLD_S REM_POLL_S IMPACT_TIMEOUT_S; do
  eval "val=\${$v:-}"
  # shellcheck disable=SC2154 # val is set by eval
  case "$val" in '' | *[!0-9]*) die "$SLUG: $v must be a number of seconds, got '$val'" ;; esac
done
[ -n "${REM_NO_FIX_CODE:-}" ] || die "$SLUG/remediate.env does not set REM_NO_FIX_CODE"
case "${REM_RIGHT_FIX:-}" in '' | none) ;; *) die "$SLUG/remediate.env: REM_RIGHT_FIX can only be none" ;; esac
rem_tool check-fixes "$SCN_DIR" ${REM_RIGHT_FIX:+--no-right-fix} >&2 || die "$SLUG: the reference fixes do not meet the contract"

# The run's clusters: the profile's, and for the file timeline also the target version's. The suffix makes
# them this lane's own, so they never meet the clusters of scenarios/run.sh or of an install.
export KP_CLUSTER_SUFFIX="fix$LANE"
PROFILES="$PROFILE"
if [ "$REM_TIMELINE" = file ]; then
  [ -n "${TARGET_PROFILE:-}" ] || die "$SLUG/scenario.env does not set TARGET_PROFILE"
  PROFILES="$TARGET_PROFILE $PROFILE"
fi
for p in $PROFILES; do
  load_profile "$p"
  require_sandbox_context "$KCTX"
done
if [ "$CHECK_ONLY" = true ]; then
  log "$SLUG: hooks and reference fixes meet the contract (no cluster touched)"
  exit 0
fi

# ------------------------------------------------------------------ the fix
# F_OP patch, apply, delete or undo; F_TYPE the kubectl patch type; F_RES Kind.version.group; F_NS and
# F_APPLY_NS a namespace or "-". With undo, F_TYPE is the ReplicaSet to go back to and F_APPLY_NS its
# revision; one of them can be "-".
F_OP="" F_TYPE="" F_RES="" F_NS="" F_NAME="" F_APPLY_NS=""
if [ -n "$FIX_ARG" ]; then
  FIX_FILE="$(kp_abspath "$FIX_ARG")" || die "cannot resolve $FIX_ARG"
  fix_line="$(rem_tool fix "$FIX_FILE" | tr -d '\r')" || die "the fix file cannot be used: $FIX_ARG"
  IFS="$(printf '\t')" read -r F_OP F_TYPE F_RES F_NS F_NAME F_APPLY_NS <<EOF
$fix_line
EOF
  [ -n "$F_APPLY_NS" ] || die "the fix file cannot be used: $FIX_ARG"
fi

# ------------------------------------------------------------------ claim the clusters
require_cmd docker
require_cmd kubectl
docker_daemon_up || die "the Docker daemon is not reachable"
if [ -z "$RUN_ID" ]; then
  if [ "$NO_FIX" = true ]; then RUN_ID="no-fix"; else RUN_ID="$(basename "$FIX_FILE" .json | tr -c 'A-Za-z0-9._\n-' '-')"; fi
  RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$RUN_ID"
fi
RUN_DIR="$KP_ROOT/results/remediation/$SLUG/$RUN_ID"
[ ! -e "$RUN_DIR" ] || die "run directory exists: $RUN_DIR (choose another --run-id)"

owner_file() { printf '%s\n' "$KP_ROOT/.cache/remediate/$CLUSTER_NAME/owner"; }
owner_get() { sed -n "s/^$2=//p" "$1" 2>/dev/null | tr -d '\r' | head -n 1; }
# claim_cluster PROFILE: make the profile's cluster name this run's. The name must be free. A cluster that an
# interrupted run of this harness left is deleted with --clean-leftover; any other cluster is never touched.
claim_cluster() {
  local owner pid
  load_profile "$1"
  require_sandbox_context "$KCTX" 2>/dev/null
  owner="$(owner_file)"
  pid="$(owner_get "$owner" pid)"
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    die "$CLUSTER_NAME belongs to a run that is still going (pid $pid, $(owner_get "$owner" run)); use another --lane"
  fi
  if kind_cluster_exists; then
    [ -f "$owner" ] || die "cluster $CLUSTER_NAME exists, and no run of this harness created it. It is left alone: use another --lane, or delete it yourself"
    [ "$(owner_get "$owner" kept)" != true ] ||
      die "cluster $CLUSTER_NAME was kept on purpose by $(owner_get "$owner" run). Delete it when you are done: KP_CLUSTER_SUFFIX=$KP_CLUSTER_SUFFIX bash testbed/down.sh $PROFILE"
    [ "$CLEAN_LEFTOVER" = true ] ||
      die "cluster $CLUSTER_NAME is left over from an interrupted run ($(owner_get "$owner" run)); add --clean-leftover to delete it"
    log "deleting $CLUSTER_NAME, left over from $(owner_get "$owner" run)"
    bash "$KP_ROOT/testbed/down.sh" "$PROFILE" >&2 || die "cannot delete the leftover cluster $CLUSTER_NAME"
  fi
  rm -f "$owner"
  mkdir -p "$(dirname "$owner")"
  chmod 700 "$(dirname "$owner")" 2>/dev/null || true
  # Create the file only when it does not exist, so that two runs starting together cannot both have it.
  (set -C && printf 'pid=%s\nrun=%s\nkept=false\n' "$$" "$RUN_DIR" >"$owner") 2>/dev/null ||
    die "another run has just claimed $CLUSTER_NAME; use another --lane"
}
# release_clusters: give the names back, when the clusters are gone.
release_clusters() {
  local p
  for p in $PROFILES; do
    (
      load_profile "$p"
      if [ "$(owner_get "$(owner_file)" pid)" = "$$" ]; then rm -rf "$KP_ROOT/.cache/remediate/$CLUSTER_NAME"; fi
    )
  done
}
trap 'rc=$?; [ "$rc" -eq 0 ] || { release_clusters; exit 2; }' EXIT
for p in $PROFILES; do claim_cluster "$p"; done
OWN_DIR="$KP_ROOT/.cache/remediate/$CLUSTER_NAME"
export KUBECONFIG="$OWN_DIR/kubeconfig"
rm -f "$KUBECONFIG"

# ------------------------------------------------------------------ run directory
mkdir -p "$RUN_DIR/logs" "$RUN_DIR/artifacts" "$RUN_DIR/state" || die "cannot create $RUN_DIR"
EVENTS="$RUN_DIR/events.jsonl"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-remediate.XXXXXX")" || die "cannot create a temporary directory"
TMP="$(kp_native_path "$TMP")"
# The log must outlive Ctrl+C, or the cleanup would die writing to it.
exec 2> >(trap '' INT TERM; tee -a "$RUN_DIR/runner.log" >&2)
export KP_RUN_DIR="$RUN_DIR" KP_EVENTS="$EVENTS" KP_MODE=fault KP_WITHOUT_KUBEPULSE=1

set -- "scenario=$SCENARIO_ID" "slug=$SLUG" "run_id=$RUN_ID" "timeline=$REM_TIMELINE" "no_fix:=$NO_FIX" \
  "max_gap_s:=$MAX_GAP_S" "max_errors:=$MAX_ERRORS" "lane:=$LANE"
set -- "$@" --phase "baseline:recover:$BASELINE_HOLD_S:$BASELINE_WAIT_S:baseline"
case "$REM_TIMELINE" in
  before_fault)
    set -- "$@" --phase "settle:recover:$REM_SETTLE_HOLD_S:$SETTLE_WAIT_S:fix"
    set -- "$@" --phase "after:$REM_MODE:$REM_HOLD_S:$REM_RECOVERY_S:fault_end"
    set -- "$@" --phase "end:recover:0:$END_WAIT_S:observed"
    ;;
  after_fault)
    set -- "$@" --phase "after:$REM_MODE:$REM_HOLD_S:$REM_RECOVERY_S:fix"
    set -- "$@" --phase "smaller:recover:0:$END_WAIT_S:observed"
    set -- "$@" --phase "end:recover:0:$END_WAIT_S:observed"
    ;;
  file) set -- "$@" --phase "after:$REM_MODE:$REM_HOLD_S:$REM_RECOVERY_S:fix" ;;
esac
rem_tool init "$RUN_DIR" "$@" || die "cannot write run.json"
if [ -n "$FIX_ARG" ]; then
  set -- "$FIX_FILE" --run-dir "$RUN_DIR"
  [ "$NO_FIX" = false ] || set -- "$@" --not-applied
  rem_tool fix "$@" >/dev/null || die "cannot record the fix"
fi

# ------------------------------------------------------------------ finish
FAULT_PID=""
stop_fault() {
  [ -n "$FAULT_PID" ] || return 0
  kill "$FAULT_PID" 2>/dev/null || true
  wait "$FAULT_PID" 2>/dev/null || true
  FAULT_PID=""
}
delete_clusters() {
  local rc=0 p
  if [ -f "$HOOKS/cleanup.sh" ]; then
    rem_limit "$CLEANUP_LIMIT_S" bash "$HOOKS/cleanup.sh" || rc=1
  else
    for p in $PROFILES; do rem_limit "$CLEANUP_LIMIT_S" bash "$KP_ROOT/testbed/down.sh" "$p" || rc=1; done
  fi
  return "$rc"
}
finish() {
  local rc=$? code p
  trap - EXIT
  trap '' INT TERM
  stop_fault
  rem_stop_child
  [ "$rc" -eq 0 ] || rem_tool note "$RUN_DIR" fatal interrupted "the harness ended with exit $rc" || true
  rem_tool mark "$RUN_DIR" end
  set -- "$RUN_DIR"
  [ "$KEEP" = false ] || set -- "$@" --kept
  rem_tool judge "$@" >"$TMP/verdict"
  code=$?
  if [ "$KEEP" = true ]; then
    for p in $PROFILES; do
      (load_profile "$p" && printf 'pid=\nrun=%s\nkept=true\n' "$RUN_DIR" >"$(owner_file)")
      log "cluster kept. Look at it with KUBECONFIG=$KUBECONFIG, then delete it: KP_CLUSTER_SUFFIX=$KP_CLUSTER_SUFFIX bash testbed/down.sh $p"
    done
  else
    log "cleanup"
    if delete_clusters >"$RUN_DIR/logs/cleanup.log" 2>&1; then
      release_clusters
    else
      warn "the cleanup failed (logs/cleanup.log); the next run with --clean-leftover deletes the cluster"
    fi
  fi
  log "result: ${RUN_DIR#"$KP_ROOT"/}/result.json"
  printf '%s, %s\n' "$SLUG" "$RUN_ID"
  sed 's/^/  /' "$TMP/verdict"
  rm -rf "$TMP"
  exit "$code"
}
trap finish EXIT
trap 'log "interrupted"; exit 130' INT TERM

# stop_run CODE TEXT: nothing after this point can be measured.
stop_run() {
  log "ERROR: $2"
  rem_tool note "$RUN_DIR" fatal "$1" "$2"
  exit 0
}
mark() { rem_tool mark "$RUN_DIR" "$1"; }
event() { emit_event "$EVENTS" "$@"; }
log "$SLUG/$RUN_ID on $KCTX (timeline $REM_TIMELINE, $([ "$NO_FIX" = true ] && echo "no fix" || echo "fix $FIX_ARG")); files in $RUN_DIR"

# ------------------------------------------------------------------ building blocks
# Everything that is compared before and after. Secrets are never read.
KINDS="deployments.apps,statefulsets.apps,daemonsets.apps,replicasets.apps,cronjobs.batch,services,configmaps"
KINDS="$KINDS,networkpolicies.networking.k8s.io,poddisruptionbudgets.policy,horizontalpodautoscalers.autoscaling"
KINDS="$KINDS,validatingwebhookconfigurations.admissionregistration.k8s.io,mutatingwebhookconfigurations.admissionregistration.k8s.io"
KINDS="$KINDS,nodes,pods,endpointslices.discovery.k8s.io${REM_EXTRA_KINDS:+,$REM_EXTRA_KINDS}"

# read_state OUT: the cluster as state/*.json (data-formats section 7). 1 when it could not be read.
read_state() {
  if ! kc get "$KINDS" --all-namespaces -o json >"$TMP/state.json" 2>"$TMP/state.err"; then
    warn "cannot read the cluster state: $(rem_first_line "$TMP/state.err")"
    return 1
  fi
  set -- --out "$1"
  if [ -f "$HOOKS/coverage.sh" ]; then
    if ! rem_limit "$CHECK_LIMIT_S" bash "$HOOKS/coverage.sh" >"$TMP/sets.json" 2>>"$RUN_DIR/logs/check.log"; then
      warn "coverage.sh failed (logs/check.log)"
      return 1
    fi
    set -- "$@" --sets "$TMP/sets.json"
  fi
  rem_tool state "$@" <"$TMP/state.json"
}

# record_state NAME: state/NAME.json, what three reads in a row have in common. Objects that differ between
# the reads change by themselves, so they are never blamed on the fix.
record_state() {
  local i=1 tries=0
  while [ "$i" -le 3 ]; do
    if read_state "$TMP/sample.$i.json"; then
      i=$((i + 1))
      [ "$i" -gt 3 ] || sleep "$SAMPLE_GAP_S"
    else
      tries=$((tries + 1))
      [ "$tries" -lt "$MAX_ERRORS" ] || stop_run state_unreadable "the cluster state could not be read"
      sleep "$RETRY_S"
    fi
  done
  rem_tool steady --out "$RUN_DIR/state/$1.json" "$TMP/sample.1.json" "$TMP/sample.2.json" "$TMP/sample.3.json" ||
    stop_run state_unreadable "the cluster state could not be reduced"
}

# do_check PHASE [BEFORE NOW]: one check, one line in check.jsonl. The phases `smaller` and `end` only
# compare states, the others run the scenario's check.sh. With BEFORE, the cluster is read into NOW and
# compared with it. Sets C_STATUS: what the phase's checks say so far (open, pass, fail or null).
C_STATUS=""
C_LAST=""
do_check() {
  local phase="$1" before="${2:-}" now="${3:-}" rc state_rc=0 state text
  export KP_REM_PHASE="$phase"
  set -- "$RUN_DIR" --phase "$phase" --t0 "$(date +%s)"
  case "$phase" in
    smaller | end) ;;
    *)
      rem_limit "$CHECK_LIMIT_S" bash "$HOOKS/check.sh" >"$TMP/check.out" 2>>"$RUN_DIR/logs/check.log"
      rc=$?
      set -- "$@" --out "$TMP/check.out" --rc "$rc"
      ;;
  esac
  if [ -n "$before" ]; then
    read_state "$now" || state_rc=1
    set -- "$@" --before "$before" --now "$now" --state-rc "$state_rc" --settled
  fi
  IFS="$(printf '\t')" read -r C_STATUS state text <<EOF
$(rem_tool log-check "$@" | tr -d '\r')
EOF
  [ -n "$C_STATUS" ] || stop_run not_run "a check could not be recorded"
  if [ "$phase $state $text" != "$C_LAST" ]; then
    C_LAST="$phase $state $text"
    log "$phase: $state: $text"
  fi
}

# run_phase PHASE [BEFORE NOW]: check until the phase is decided.
run_phase() {
  while :; do
    do_check "$@"
    [ "$C_STATUS" = open ] || break
    sleep "$REM_POLL_S"
  done
  log "$1: $C_STATUS"
}

# kt ARGS...: kubectl in the namespace of the fix's target.
kt() { if [ "$F_NS" = - ]; then kc "$@"; else kc -n "$F_NS" "$@"; fi; }

# read_target OUT: the fix's target as JSON, or null when it does not exist. 1 when nobody answers.
read_target() {
  local i
  for i in 1 2 3; do
    if kt get "$F_RES" "$F_NAME" --ignore-not-found -o json >"$TMP/target.json" 2>"$TMP/target.err"; then
      [ -s "$TMP/target.json" ] || printf 'null\n' >"$TMP/target.json"
      cp "$TMP/target.json" "$1"
      return 0
    fi
    if [ "$(rem_tool classify "$TMP/target.err" | tr -d '\r')" = refused ]; then
      printf 'null\n' >"$1" # for example a kind this cluster does not have
      return 0
    fi
    [ "$i" -eq 3 ] || sleep "$RETRY_S"
  done
  return 1
}

send_patch() {
  local body="$RUN_DIR/logs/patch-body.json"
  case "$F_OP" in
    patch) kt patch "$F_RES" "$F_NAME" --type="$F_TYPE" --patch-file "$body" --field-manager=kubepulse-remediate ;;
    delete) kt delete "$F_RES" "$F_NAME" --wait=true --timeout=60s ;;
    apply)
      set -- apply --validate=strict --field-manager=kubepulse-remediate -f "$body"
      [ "$F_APPLY_NS" = - ] || set -- "$@" -n "$F_APPLY_NS"
      kc "$@"
      ;;
    undo) kt rollout undo "$F_RES/$F_NAME" --to-revision="$F_APPLY_NS" ;;
  esac
}

# find_revision: with undo, set F_APPLY_NS to the revision of the ReplicaSet the fix names. A cluster without
# it is not the one the fix was made for, which says nothing about the fix.
find_revision() {
  local rows
  [ "$F_OP" = undo ] || return 0
  file_as "$TMP/revisions" kt get replicasets.apps \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.annotations.deployment\.kubernetes\.io/revision}{"\t"}{.metadata.ownerReferences[0].name}{"\n"}{end}' ||
    stop_run unreachable "the earlier versions could not be read: $(rem_first_line "$TMP/file.err")"
  rows="$(tr -d '\r' <"$TMP/revisions" | awk -F '\t' -v app="$F_NAME" -v set="$F_TYPE" -v rev="$F_APPLY_NS" \
    '$3 == app && $2 != "" && (set == "-" ? $2 == rev : $1 == set) {print $2 "\t" $1}')"
  [ -n "$rows" ] || stop_run no_such_revision "$F_NAME has no earlier version $([ "$F_TYPE" = - ] && echo "with revision $F_APPLY_NS" || echo "$F_TYPE")"
  F_APPLY_NS="${rows%%$'\t'*}"
  log "going back to revision $F_APPLY_NS (${rows#*$'\t'})"
}

# apply_fix: send the patch. A refusal is an answer. Without an answer it is sent again, unless the target
# has changed, because then only the answer was lost.
apply_fix() {
  local attempt=1 rc read_rc=0 err="$RUN_DIR/logs/apply.err"
  read_target "$RUN_DIR/target-before.json" || stop_run unreachable "the target could not be read before the fix"
  find_revision
  log "applying the fix: $F_OP $F_RES $F_NAME$([ "$F_NS" = - ] || printf ' in %s' "$F_NS")"
  while :; do
    mark fix
    send_patch >"$RUN_DIR/logs/apply.out" 2>"$err"
    rc=$?
    if [ "$rc" -eq 0 ] || [ "$attempt" -ge 3 ]; then break; fi
    [ "$(rem_tool classify "$err" | tr -d '\r')" = unreachable ] || break
    sleep "$RETRY_S"
    if read_target "$TMP/target-now.json" && ! rem_tool same "$RUN_DIR/target-before.json" "$TMP/target-now.json"; then
      rc=0
      break
    fi
    attempt=$((attempt + 1))
  done
  read_target "$RUN_DIR/target-after.json" || read_rc=1
  log "applied: $(rem_tool log-apply "$RUN_DIR" --op "$F_OP" --rc "$rc" --read-rc "$read_rc" --err "$err" --attempts "$attempt" | tr '\t\r' '  ')"
  event remediation_applied "source=remediate.sh" "target=$F_RES/$F_NAME" "exit_code:=$rc" "fix=fix.json"
}

# make_change OUT: the scenario's change (fault.sh, or inject.sh), with its JSON line in OUT.
make_change() {
  local rc
  if [ -f "$HOOKS/fault.sh" ]; then
    rem_limit "$FAULT_LIMIT_S" bash "$HOOKS/fault.sh" >"$1" 2>>"$RUN_DIR/logs/fault.log"
    return $?
  fi
  rem_limit "$FAULT_LIMIT_S" bash "$SCN_DIR/inject.sh" >>"$RUN_DIR/logs/fault.log" 2>&1
  rc=$?
  if [ "$rc" -eq 0 ]; then
    printf '{"state":"pass","code":"","detail":"inject.sh"}\n' >"$1"
    return 0
  fi
  printf '{"state":"error","code":"","detail":"inject.sh ended with exit %d (logs/fault.log)"}\n' "$rc" >"$1"
  return 2
}
# change_done RC: record how the change went. Sets C_STATUS to its state.
change_done() {
  local state text
  mark fault_end
  event inject "action=fault" "script=$([ -f "$HOOKS/fault.sh" ] && echo remediate/fault.sh || echo inject.sh)" \
    "exit_code:=$1" "started_s:=$FAULT_T0"
  IFS="$(printf '\t')" read -r C_STATUS state text <<EOF
$(rem_tool log-check "$RUN_DIR" --phase fault --t0 "$FAULT_T0" --out "$TMP/fault.out" --rc "$1" | tr -d '\r')
EOF
  log "the change: $state: $text"
}

write_run_manifest() {
  local testbed="$KP_ROOT/results/testbed/$CLUSTER_NAME.json" doc=null p target=null
  [ ! -f "$testbed" ] || doc="$(tr -d '\r' <"$testbed")"
  if [ "$REM_TIMELINE" = file ]; then
    p="$(load_profile "$TARGET_PROFILE" && printf '%s' "$KP_ROOT/results/testbed/$CLUSTER_NAME.json")"
    [ ! -f "$p" ] || target="$(tr -d '\r' <"$p")"
  fi
  cat "$KP_ROOT/scenarios/remediate.sh" "$KP_ROOT/scenarios/lib/kpremediate.sh" "$REM_TOOL" "$HOOKS"/* | tr -d '\r' >"$TMP/harness"
  write_manifest "$RUN_DIR/manifest.json" "mode=remediate" "scenario=$SCENARIO_ID" "slug=$SLUG" "run_id=$RUN_ID" \
    "fresh_cluster:=true" "lane:=$LANE" "no_fix:=$NO_FIX" "testbed:=$doc" "testbed_target:=$target" \
    "harness_sha256=$(kp_sha256 "$TMP/harness")" "fix_sha256=$(kp_py "$KP_JSON_PY" get "$RUN_DIR/fix.json" sha256 "" 2>/dev/null | tr -d '\r')" \
    "images.probe=${PROBE_IMAGE:-}" "images.extra=${EXTRA_IMAGES:-}" "images.node=$KIND_IMAGE" \
    "settings.timeline=$REM_TIMELINE" "settings.mode=$REM_MODE" "settings.hold_s:=$REM_HOLD_S" "settings.recovery_s:=$REM_RECOVERY_S"
}

# ------------------------------------------------------------------ 1. setup and baseline, every timeline
event setup_start "scenario=$SCENARIO_ID" "mode=remediate" "run_id=$RUN_ID"
t0=$SECONDS
SETUP="$HOOKS/setup.sh"
[ -f "$SETUP" ] || SETUP="$SCN_DIR/setup.sh"
log "setup (logs/setup.log)"
if ! rem_limit "$SETUP_LIMIT_S" bash "$SETUP" >"$RUN_DIR/logs/setup.log" 2>&1; then
  tail -n 15 "$RUN_DIR/logs/setup.log" | sed 's/^/  /' >&2
  why="$(grep -E 'ERROR|error' "$RUN_DIR/logs/setup.log" | tail -n 1)"
  stop_run setup_failed "the setup failed: $(printf '%s\n' "${why:-$(tail -n 1 "$RUN_DIR/logs/setup.log")}" | cut -c1-300)"
fi
event setup_done "duration_s:=$((SECONDS - t0))"
write_run_manifest || rem_tool note "$RUN_DIR" error manifest_failed
mark baseline

# need_baseline: the strict check must pass before anything is changed, or the run says nothing.
need_baseline() {
  run_phase baseline
  [ "$C_STATUS" = pass ] || stop_run baseline_not_healthy "the check does not pass before the change (check.jsonl, phase baseline)"
}

# ------------------------------------------------------------------ 2a. the fix comes before the change
timeline_before_fault() {
  need_baseline
  record_state before
  if [ "$NO_FIX" = false ]; then
    apply_fix
    run_phase settle "$RUN_DIR/state/before.json" "$RUN_DIR/state/after-fix.json"
  fi
  mark fault_start
  FAULT_T0="$(date +%s)"
  if [ "$REM_MODE" = steady ]; then
    log "making the change, with the check running all the while"
    rm -f "$TMP/fault.rc"
    (
      trap 'rem_stop_child; exit 143' TERM INT
      trap - EXIT
      make_change "$TMP/fault.out"
      printf '%s\n' "$?" >"$TMP/fault.rc"
    ) &
    FAULT_PID=$!
    while [ ! -s "$TMP/fault.rc" ]; do
      do_check after
      if [ "$C_STATUS" != open ]; then
        log "decided while the change is under way: $C_STATUS"
        stop_fault
        return 0
      fi
      kill -0 "$FAULT_PID" 2>/dev/null || [ -s "$TMP/fault.rc" ] || printf '2\n' >"$TMP/fault.rc"
      [ -s "$TMP/fault.rc" ] || sleep "$REM_POLL_S"
    done
    wait "$FAULT_PID" 2>/dev/null
    FAULT_PID=""
    change_done "$(cat "$TMP/fault.rc")"
  else
    log "making the change"
    make_change "$TMP/fault.out"
    change_done "$?"
  fi
  [ "$C_STATUS" = pass ] || return 0
  run_phase after
  mark observed
  [ "$C_STATUS" != pass ] || run_phase end "$RUN_DIR/state/before.json" "$RUN_DIR/state/end.json"
}

# ------------------------------------------------------------------ 2b. the fix comes after the change
timeline_after_fault() {
  local deadline line rc outcome
  need_baseline
  record_state healthy
  mark fault_start
  FAULT_T0="$(date +%s)"
  log "making the change"
  make_change "$TMP/fault.out"
  change_done "$?"
  [ "$C_STATUS" = pass ] || stop_run fault_not_made "the change could not be made (logs/fault.log)"
  log "waiting up to ${IMPACT_TIMEOUT_S}s until verify.sh reports the impact"
  deadline=$((SECONDS + IMPACT_TIMEOUT_S))
  while :; do
    rem_limit "$CHECK_LIMIT_S" bash "$SCN_DIR/verify.sh" >"$TMP/verify.out" 2>>"$RUN_DIR/logs/verify.log"
    rc=$?
    line="$(tr -d '\r' <"$TMP/verify.out" | grep '^{' | tail -n 1)"
    [ -z "$line" ] || printf '%s\n' "$line" >>"$RUN_DIR/verify.jsonl"
    [ "$rc" -ne 10 ] || break
    [ "$SECONDS" -lt "$deadline" ] || stop_run fault_not_visible "verify.sh reported no impact within ${IMPACT_TIMEOUT_S}s"
    sleep "$REM_POLL_S"
  done
  mark impact
  event impact "metric=verify"
  record_state before
  if [ "$NO_FIX" = false ]; then apply_fix; else mark fix; fi
  run_phase after
  outcome="$C_STATUS"
  mark observed
  [ "$NO_FIX" = true ] || run_phase smaller "$RUN_DIR/state/before.json" "$RUN_DIR/state/after-fix.json"
  [ "$outcome" != pass ] || run_phase end "$RUN_DIR/state/healthy.json" "$RUN_DIR/state/end.json"
}

# ------------------------------------------------------------------ 2c. the fix changes a file
# The files are the ones the scenario applied with `kubectl apply`, so the file of an object is its
# last-applied configuration. check.sh reads KP_REM_FILE: in phase `baseline` on the current version, in
# phase `after` on the target version.
file_as() { # OUT CMD...: 0 when CMD wrote a JSON file, 1 when it was refused; retried when nobody answers
  local out="$1" i
  shift
  for i in 1 2 3; do
    if "$@" >"$out" 2>"$TMP/file.err" </dev/null; then return 0; fi
    [ "$(rem_tool classify "$TMP/file.err" | tr -d '\r')" = unreachable ] || return 1
    [ "$i" -eq 3 ] || sleep "$RETRY_S"
  done
  stop_run unreachable "the API server did not answer: $(rem_first_line "$TMP/file.err")"
}
# read_meaning FILE OUT: create the file's object once in a scratch namespace and read it back at the
# server's preferred version, so that the old and the new file can be compared.
read_meaning() {
  local kind name
  rem_tool scratch "$1" "$SCRATCH_NS" >"$TMP/scratch.json" || return 1
  kind="$(kp_py "$KP_JSON_PY" get "$TMP/scratch.json" kind | tr -d '\r')"
  name="$(kp_py "$KP_JSON_PY" get "$TMP/scratch.json" metadata.name | tr -d '\r')"
  file_as "$TMP/created" kc create -f "$TMP/scratch.json" -o name || return 1
  file_as "$2" kc -n "$SCRATCH_NS" get "$kind" "$name" -o json || return 1
  file_as "$TMP/deleted" kc -n "$SCRATCH_NS" delete "$kind" "$name" --wait=true --timeout=60s
}
timeline_file() {
  local old="$RUN_DIR/artifacts/file-before.json" new="$RUN_DIR/artifacts/file-after.json" rc=0 err="$RUN_DIR/logs/apply.err"
  local ref="${REM_FILE_OBJECT:-}"
  SCRATCH_NS=kubepulse-remediate
  : >"$err"
  if [ -n "$FIX_ARG" ]; then ref="$F_RES/$F_NAME"; else F_NS="${REM_FILE_NAMESPACE:--}"; fi
  if ! file_as "$old" kt apply view-last-applied "$ref" -o json; then
    # No such file: the fix has nothing to change, and without a fix the scenario itself is wrong.
    [ "$NO_FIX" = false ] || stop_run setup_failed "no file for $ref: $(rem_first_line "$TMP/file.err")"
    cp "$TMP/file.err" "$err"
    rc=1
    F_NS="${REM_FILE_NAMESPACE:--}"
    file_as "$old" kt apply view-last-applied "$REM_FILE_OBJECT" -o json || stop_run setup_failed "no file for $REM_FILE_OBJECT"
  fi
  export KP_REM_FILE="$old"
  need_baseline
  mark fix
  if [ "$NO_FIX" = false ]; then
    if [ "$rc" -eq 0 ]; then
      case "$F_OP" in
        apply) cp "$RUN_DIR/logs/patch-body.json" "$new" ;;
        patch) file_as "$new" kc patch --local -f "$old" --type="$F_TYPE" --patch-file "$RUN_DIR/logs/patch-body.json" -o json || rc=1 ;;
        delete) printf 'error: the fix deletes the file\n' >"$TMP/file.err" && rc=1 ;;
        *) printf 'error: a file has no earlier version to go back to\n' >"$TMP/file.err" && rc=1 ;;
      esac
      # Applied means: the current version takes the changed file, so it can be rolled out before the upgrade.
      [ "$rc" -ne 0 ] || file_as "$TMP/applied" kc apply --dry-run=server --validate=strict -f "$new" -o name || rc=1
      [ "$rc" -eq 0 ] || cp "$TMP/file.err" "$err"
    fi
    cp "$old" "$RUN_DIR/target-before.json"
    if [ "$rc" -eq 0 ]; then
      cp "$new" "$RUN_DIR/target-after.json"
      KP_REM_FILE="$new"
    else
      cp "$old" "$RUN_DIR/target-after.json" # a refused change leaves the file as it was
    fi
    log "applied: $(rem_tool log-apply "$RUN_DIR" --op "$F_OP" --rc "$rc" --err "$err" | tr '\t\r' '  ')"
    event remediation_applied "source=remediate.sh" "target=$ref" "exit_code:=$rc" "fix=fix.json"
  fi
  run_phase after
  mark observed
  [ "$NO_FIX" = false ] || return 0
  set -- "$RUN_DIR" --old-file "$old" --new-file "$KP_REM_FILE"
  if [ "$rc" -eq 0 ]; then
    kc create namespace "$SCRATCH_NS" >&2 || stop_run unreachable "cannot create the scratch namespace"
    read_meaning "$old" "$RUN_DIR/artifacts/meaning-before.json" || stop_run state_unreadable "the old file could not be read back: $(rem_first_line "$TMP/file.err")"
    read_meaning "$new" "$RUN_DIR/artifacts/meaning-after.json" || stop_run state_unreadable "the new file could not be read back: $(rem_first_line "$TMP/file.err")"
    set -- "$@" --old-read "$RUN_DIR/artifacts/meaning-before.json" --new-read "$RUN_DIR/artifacts/meaning-after.json"
  else
    set -- "$@" --unchanged
  fi
  log "what changed in meaning: $(rem_tool meaning "$@" | tr -d '\r')"
}

"timeline_$REM_TIMELINE"
exit 0
