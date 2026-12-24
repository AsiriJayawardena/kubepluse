#!/usr/bin/env bash
# scenarios/run-t2.sh: run one Tier 2 scenario (a real kubeadm upgrade on VMs, testbed/vm/) in fault
# or control mode and write the run directory results/tier2/<slug>/<run-id>/
# (docs/specs/data-formats.md section 7). scenarios/run.sh hands scenarios with TIER=2 here; its
# --check validates them. UNTESTED against real VMs.
#
# usage: scenarios/run-t2.sh <scenario-dir> [--control] [--keep-cluster] [--run-id ID] [--reuse-cluster]
#
#   --control         control.sh instead of inject.sh (impact is never expected)
#   --keep-cluster    skip the teardown, to investigate a failed run (then run the teardown in
#                     <run>/teardown.txt yourself; on Azure the VMs keep costing money)
#   --run-id ID       run directory name (default <UTC timestamp>-<fault|control>)
#   --reuse-cluster   development only: allow existing VMs; the run is marked not reportable
#
# Timeline. The latent change (inject.sh or control.sh) comes BEFORE snapshot-pre: the pre-change
# ground truth of a real-upgrade scenario is about the state the upgrade meets, and the trigger is
# the upgrade itself.
#   static checks (nothing created) -> run directory, teardown.txt written and printed ->
#   setup.sh (testbed/vm/create.sh, cluster-init.sh) -> manifest.json -> inject.sh | control.sh
#   (event inject, phase precondition) -> verify.sh healthy within PRECONDITION_TIMEOUT_S ->
#   snapshot-pre/ (node facts over SSH) -> kubepulse analyze -> collect.sh (artifacts/pre) ->
#   the real upgrade (testbed/vm/upgrade.sh --steps-only: step_start and step_end events) while
#   verify.sh is polled, then for IMPACT_TIMEOUT_S after the last step (impact, no_impact,
#   recover) -> collect.sh (artifacts/post) -> snapshot-post/ -> result.json -> teardown
#   (testbed/vm/down.sh, which waits and confirms; teardown.json) unless --keep-cluster.
#
# scenario.env, besides the run.sh contract and the Tier 2 keys (TIER=2, PROFILE=tier2-vm,
# K8S_FROM, K8S_TO, T2_NAME, T2_WORKERS, CALICO_VERSION): PRECONDITION_TIMEOUT_S (default 600),
# UPGRADE_TIMEOUT_S (default 3600), MAX_PROBE_ERRORS (consecutive, default 40: the API server
# restarts during `kubeadm upgrade apply`), POST_IMPACT_OBSERVE_S (default 0), PRECHANGE_MATCH
# (control: check both modes for unexpected high-or-above findings, as S10 needs).
set -uo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")/.." && pwd)/testbed/vm/lib-vm.sh"
KP_LOG_TAG=run-t2
SCENARIO_TOOL="$KP_ROOT/scenarios/lib/scenario_tool.py"

SCN_ARG=""
MODE=fault
KEEP=false
RUN_ID=""
REUSE=false
while [ $# -gt 0 ]; do
  case "$1" in
    --control) MODE=control ;;
    --keep-cluster) KEEP=true ;;
    --run-id)
      [ $# -ge 2 ] || die "--run-id needs a value"
      RUN_ID="$2"
      shift
      ;;
    --run-id=*) RUN_ID="${1#--run-id=}" ;;
    --reuse-cluster) REUSE=true ;;
    -h | --help)
      sed -n '2,31p' "$KP_ROOT/scenarios/run-t2.sh" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    -*) die "unknown option $1 (see --help)" ;;
    *)
      [ -z "$SCN_ARG" ] || die "only one scenario directory"
      SCN_ARG="$1"
      ;;
  esac
  shift
done
[ -n "$SCN_ARG" ] || die "usage: scenarios/run-t2.sh <scenario-dir> [--control] [--keep-cluster] [--run-id ID] [--reuse-cluster]"
if [ -n "$RUN_ID" ]; then
  case "$RUN_ID" in *[!A-Za-z0-9._-]* | .*) die "invalid --run-id '$RUN_ID'" ;; esac
fi
bash "$KP_ROOT/scenarios/run.sh" "$SCN_ARG" --check || die "$SCN_ARG does not meet the scenario contract"
t2_use_scenario "$SCN_ARG"
SCN_DIR="$T2_SCENARIO_DIR"
SLUG="$(basename "$SCN_DIR")"
case "$SLUG" in _*) die "$SLUG is a template" ;; esac

# ------------------------------------------------------------------ load and static checks
load_vm_env
[ "${TIER:-1}" = 2 ] || die "$SLUG is not a Tier 2 scenario (scenario.env TIER=2); use scenarios/run.sh"
PRECONDITION_TIMEOUT_S="${PRECONDITION_TIMEOUT_S:-600}"
UPGRADE_TIMEOUT_S="${UPGRADE_TIMEOUT_S:-3600}"
MAX_PROBE_ERRORS="${MAX_PROBE_ERRORS:-40}"
POST_IMPACT_OBSERVE_S="${POST_IMPACT_OBSERVE_S:-0}"
t2_require_provider_tools
require_cmd kubectl
require_sandbox_context "$T2_CONTEXT"
t2_check_provider_config
if [ "$MODE" = fault ]; then IMPACT_EXPECTED="$EXPECT_IMPACT"; else IMPACT_EXPECTED=false; fi
FRESH=true
if t2_cluster_exists; then
  if [ "$REUSE" = true ]; then
    FRESH=false
    warn "reusing the existing $T2_PREFIX (--reuse-cluster): this run is not reportable"
  else
    die "$T2_PREFIX already exists. Reported runs start fresh: run '$(t2_teardown_cmd)' (or T2_NAME=$T2_NAME bash testbed/vm/down.sh) first, or --reuse-cluster for development."
  fi
fi

[ -n "$RUN_ID" ] || RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$MODE"
RUN_DIR="$KP_ROOT/results/tier2/$SLUG/$RUN_ID"
[ ! -e "$RUN_DIR" ] || die "run directory exists: $RUN_DIR (choose another --run-id)"
mkdir -p "$RUN_DIR/logs" "$RUN_DIR/artifacts" "$RUN_DIR/evidence" || die "cannot create $RUN_DIR"
EVENTS="$RUN_DIR/events.jsonl"
VERIFY="$RUN_DIR/verify.jsonl"
exec 2> >(tee -a "$RUN_DIR/runner.log" >&2)
# The teardown command comes first, before setup creates anything.
t2_write_teardown "$RUN_DIR"
T2_RUN_DIR="$RUN_DIR"
export T2_RUN_DIR KP_RUN_DIR="$RUN_DIR" KP_EVENTS="$EVENTS" KP_MODE="$MODE"
log "run $SLUG/$RUN_ID ($MODE) on $T2_PROVIDER, $K8S_FROM -> $K8S_TO; artifacts in ${RUN_DIR#"$KP_ROOT"/}"

# ------------------------------------------------------------------ state and finish
ERRORS=""
add_error() {
  ERRORS="$ERRORS${ERRORS:+,}\"$1\""
  warn "run error: $1"
}
FATAL=false
CREATED=false
T_INJECT=""
T_UPGRADE_START=""
T_UPGRADE_END=""
UPGRADE_RC=""
UPGRADE_PID=""
T_IMPACT=""
IMPACT_LATENCY_S=""
IMPACT_OBSERVED=false
FINAL_STATE=""
PROBES=0
PRECHANGE='{"status":"not_run"}'
RESULT_WRITTEN=false
LAST_PROBE_OK=false

# Same rule as scenarios/run.sh (not_reportable_reason): fresh cluster, no error, last probe worked.
not_reportable_reason() {
  if [ "$FRESH" != true ]; then
    printf 'reused cluster (--reuse-cluster)'
  elif [ -n "$ERRORS" ]; then
    printf 'run recorded errors: %s' "$ERRORS" | tr -d '"'
  elif [ "$LAST_PROBE_OK" != true ]; then
    printf 'impact window not fully observed: the last verify probe failed or none ran'
  fi
}

# jstr KEY VALUE: KEY=VALUE, or KEY:=null when VALUE is empty.
jstr() { if [ -n "$2" ]; then printf '%s=%s\n' "$1" "$2"; else printf '%s:=null\n' "$1"; fi; }

write_result() {
  local pass=false json reason reportable=true nr_reason=not_reportable_reason:=null
  reason="$(not_reportable_reason)"
  if [ -n "$reason" ]; then
    reportable=false
    nr_reason="not_reportable_reason=$reason"
  fi
  if [ "$FATAL" = false ] && [ "$IMPACT_OBSERVED" = "$IMPACT_EXPECTED" ]; then pass=true; fi
  json="$(kp_py "$KP_JSON_PY" object --pretty \
    "scenario=$SCENARIO_ID" "slug=$SLUG" "mode=$MODE" "run_id=$RUN_ID" "tier:=2" "provider=$T2_PROVIDER" \
    "impact_observed:=$IMPACT_OBSERVED" "impact_expected:=$IMPACT_EXPECTED" "pass:=$pass" \
    "$(jstr t_inject "$T_INJECT")" "$(jstr t_upgrade_start "$T_UPGRADE_START")" "$(jstr t_upgrade_end "$T_UPGRADE_END")" \
    "upgrade_exit_code:=${UPGRADE_RC:-null}" "$(jstr t_impact "$T_IMPACT")" "impact_latency_s:=${IMPACT_LATENCY_S:-null}" \
    "impact_latency_basis=seconds from the start of the upgrade" \
    "impact_timeout_s:=$IMPACT_TIMEOUT_S" "$(jstr final_state "$FINAL_STATE")" "probes:=$PROBES" \
    "prechange:=$PRECHANGE" "errors:=[$ERRORS]" "fresh_cluster:=$FRESH" \
    "reportable:=$reportable" "$nr_reason" "ground_truth:=null" "cluster_kept:=$KEEP" \
    "written_at=$(utc_now)")" || json=""
  if [ -n "$json" ] && [ -f "$RUN_DIR/ground-truth.json" ] && kp_py "$KP_JSON_PY" check-json "$RUN_DIR/ground-truth.json" 2>/dev/null; then
    json="$(printf '%s\n' "$json" | kp_py -c '
import json, sys
result = json.load(sys.stdin)
with open(sys.argv[1], "r", encoding="utf-8") as fh:
    result["ground_truth"] = json.load(fh)
sys.stdout.write(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
' "$(kp_native_path "$RUN_DIR/ground-truth.json")")" || json=""
  fi
  if [ -n "$json" ]; then printf '%s\n' "$json" >"$RUN_DIR/result.json"; else warn "could not encode result.json"; fi
  RESULT_WRITTEN=true
  PASS="$pass"
}

teardown() {
  local rc confirmed=false
  log "teardown: $(t2_teardown_cmd)"
  bash "$KP_ROOT/testbed/vm/down.sh" >"$RUN_DIR/logs/cleanup.log" 2>&1
  rc=$?
  if [ "$rc" -eq 0 ]; then confirmed=true; fi
  kp_py "$KP_JSON_PY" object --pretty --ts "command=$(t2_teardown_cmd)" "exit_code:=$rc" "confirmed:=$confirmed" \
    "log=logs/cleanup.log" >"$RUN_DIR/teardown.json" || true
  if [ "$confirmed" = true ]; then
    log "teardown confirmed (logs/cleanup.log)"
  else
    warn "TEARDOWN FAILED (exit $rc, logs/cleanup.log). Run it yourself now: $(t2_teardown_cmd)"
  fi
}

finish() {
  local rc=$?
  trap - EXIT INT TERM
  if [ -n "$UPGRADE_PID" ]; then kill "$UPGRADE_PID" 2>/dev/null || true; fi
  [ "$RESULT_WRITTEN" = true ] || {
    [ "$rc" -eq 0 ] || FATAL=true
    write_result
  }
  if [ "$CREATED" = false ]; then
    log "nothing was created; no teardown needed"
  elif [ "$KEEP" = true ]; then
    log "--keep-cluster: $T2_PREFIX left running. Inspect with KUBECONFIG=.cache/vm/$T2_PREFIX/kubeconfig kubectl --context $T2_CONTEXT ..., then tear down: $(t2_teardown_cmd)"
  else
    teardown
  fi
  log "result: pass=${PASS:-false} impact_observed=$IMPACT_OBSERVED impact_expected=$IMPACT_EXPECTED -> ${RUN_DIR#"$KP_ROOT"/}/result.json"
  if [ "${PASS:-false}" = true ]; then exit 0; fi
  exit 1
}
trap finish EXIT
trap 'add_error interrupted; FATAL=true; exit 130' INT TERM

fatal() { # error-id message
  add_error "$1"
  FATAL=true
  log "ERROR: $2"
  exit 1
}

run_logged() { # name cmd...
  local name="$1" rc
  shift
  "$@" 2>&1 | tee "$RUN_DIR/logs/$name.log" >&2
  rc=${PIPESTATUS[0]}
  return "$rc"
}

# probe PHASE: run verify.sh once, append its line to verify.jsonl; sets V_RC V_STATE V_TS V_VALUE V_METRIC.
probe() {
  local line out="$RUN_DIR/logs/.verify.out"
  bash "$SCN_DIR/verify.sh" >"$out" 2>>"$RUN_DIR/logs/verify.log"
  V_RC=$?
  line="$(tr -d '\r' <"$out" | grep -v '^[[:space:]]*$' | tail -n 1)"
  rm -f "$out"
  PROBES=$((PROBES + 1))
  case "$line" in
    '{'*'}') ;;
    *) line="$(kp_py "$KP_JSON_PY" object --ts "metric=verify" "value:=null" "state=error" "error=no JSON from verify.sh (exit $V_RC)")" ;;
  esac
  printf '%s\n' "$line" >>"$VERIFY"
  IFS="$(printf '\t')" read -r V_STATE V_TS V_VALUE V_METRIC <<EOF
$(printf '%s' "$line" | kp_py "$KP_JSON_PY" fields - state ts value metric | tr -d '\r')
EOF
  case "$V_STATE" in '' | null) V_STATE=error ;; esac
  [ -n "$V_VALUE" ] || V_VALUE=null
  [ "$V_TS" != null ] || V_TS=""
  log "verify ($1): state=$V_STATE value=$V_VALUE exit=$V_RC"
}

# ------------------------------------------------------------------ 1. setup
emit_event "$EVENTS" setup_start "scenario=$SCENARIO_ID" "mode=$MODE" "run_id=$RUN_ID" "tier:=2" "provider=$T2_PROVIDER"
setup_t0=$SECONDS
CREATED=true
run_logged setup bash "$SCN_DIR/setup.sh" || fatal setup_failed "setup.sh failed (logs/setup.log)"
emit_event "$EVENTS" setup_done "duration_s:=$((SECONDS - setup_t0))"

# ------------------------------------------------------------------ 2. manifest
set --
while IFS= read -r kv; do
  [ -n "$kv" ] && set -- "$@" "$kv"
done <<EOF
$(t2_manifest_args)
EOF
write_manifest "$RUN_DIR/manifest.json" "$@" \
  "scenario=$SCENARIO_ID" "slug=$SLUG" "mode=$MODE" "run_id=$RUN_ID" "seed:=${SEED:-null}" \
  "fresh_cluster:=$FRESH" "images.probe=${PROBE_IMAGE:-}" \
  "scenario_yaml_sha256=$(kp_sha256 "$SCN_DIR/scenario.yaml")" "teardown_file=teardown.txt" \
  "settings.current_version=$CURRENT_VERSION" "settings.target_version=$TARGET_VERSION" \
  "settings.impact_timeout_s:=$IMPACT_TIMEOUT_S" "settings.poll_interval_s:=$POLL_INTERVAL_S" \
  "settings.post_impact_observe_s:=$POST_IMPACT_OBSERVE_S" "settings.precondition_timeout_s:=$PRECONDITION_TIMEOUT_S" \
  "settings.upgrade_timeout_s:=$UPGRADE_TIMEOUT_S" "settings.max_probe_errors:=$MAX_PROBE_ERRORS" \
  "settings.analyze_args=${ANALYZE_ARGS:-}" "settings.expect_impact:=$EXPECT_IMPACT" ||
  add_error manifest_failed

# ------------------------------------------------------------------ 3. precondition (inject or control)
if [ "$MODE" = fault ]; then ACTION_SCRIPT=inject.sh; else ACTION_SCRIPT=control.sh; fi
T_INJECT="$(utc_now)"
log "$MODE precondition: $ACTION_SCRIPT"
run_logged inject bash "$SCN_DIR/$ACTION_SCRIPT"
irc=$?
emit_event "$EVENTS" inject "ts=$T_INJECT" "action=$MODE" "script=$ACTION_SCRIPT" "phase=precondition" "exit_code:=$irc" "ts_end=$(utc_now)"
[ "$irc" -eq 0 ] || fatal inject_failed "$ACTION_SCRIPT exited $irc (logs/inject.log)"

healthy=false
pre_t0=$SECONDS
while [ $((SECONDS - pre_t0)) -lt "$PRECONDITION_TIMEOUT_S" ]; do
  probe baseline
  if [ "$V_RC" -eq 0 ]; then
    healthy=true
    break
  fi
  sleep "$POLL_INTERVAL_S"
done
[ "$healthy" = true ] || fatal baseline_not_healthy "verify.sh is not healthy within ${PRECONDITION_TIMEOUT_S}s after the precondition (state $V_STATE)"

# ------------------------------------------------------------------ 4. snapshot-pre and analysis
if run_logged snapshot-pre t2_snapshot "$RUN_DIR/snapshot-pre" "$RUN_DIR/artifacts/nodefacts-pre.jsonl"; then
  snap_id="$(kp_py "$KP_JSON_PY" get "$RUN_DIR/snapshot-pre/meta.json" id "" | tr -d '\r')"
  emit_event "$EVENTS" snapshot_pre "ok:=true" "snapshot_id=$snap_id" "dir=snapshot-pre"
  SNAPSHOT_OK=true
else
  emit_event "$EVENTS" snapshot_pre "ok:=false" "error=snapshot_failed"
  add_error snapshot_pre_failed
  SNAPSHOT_OK=false
fi

find_cli() {
  if [ -n "${KUBEPULSE_CLI:-}" ]; then
    printf '%s\n' "$KUBEPULSE_CLI"
  elif command -v kubepulse >/dev/null 2>&1; then
    printf '%s\n' kubepulse
  elif command -v uv >/dev/null 2>&1 && [ -f "$KP_ROOT/core/pyproject.toml" ]; then
    printf '%s\n' "uv run kubepulse (in core/)"
  else
    return 1
  fi
}
run_cli() {
  case "$cli" in
    "uv run kubepulse (in core/)") (cd "$KP_ROOT/core" && uv run --quiet kubepulse "$@") ;;
    *)
      # shellcheck disable=SC2086 # KUBEPULSE_CLI may be a multi-word command
      $cli "$@"
      ;;
  esac
}
if [ "$SNAPSHOT_OK" != true ]; then
  emit_event "$EVENTS" analyze_failed "reason=no_snapshot"
  PRECHANGE='{"status":"analyze_failed","reason":"no_snapshot"}'
elif cli="$(find_cli)"; then
  emit_event "$EVENTS" analyze_start "cli=$cli" "target=$TARGET_VERSION"
  # shellcheck disable=SC2086 # ANALYZE_ARGS is a list of flags without spaces inside a flag
  run_cli analyze --snapshot "$RUN_DIR/snapshot-pre" --target "$TARGET_VERSION" --format json ${ANALYZE_ARGS:-} \
    >"$RUN_DIR/findings.json.tmp" 2>"$RUN_DIR/logs/analyze.log"
  arc=$?
  if { [ "$arc" -eq 0 ] || [ "$arc" -eq 3 ]; } &&
    kp_py "$KP_JSON_PY" check-json "$RUN_DIR/findings.json.tmp" --require findings 2>>"$RUN_DIR/logs/analyze.log"; then
    mv -f "$RUN_DIR/findings.json.tmp" "$RUN_DIR/findings.json"
    nfind="$(kp_py "$KP_JSON_PY" get "$RUN_DIR/findings.json" findings | kp_py -c 'import json,sys; print(len(json.load(sys.stdin)))' | tr -d '\r')"
    emit_event "$EVENTS" analyze_done "findings:=${nfind:-null}"
    # Control runs, and scenarios whose expectation is "nothing high or above" in both modes (S10,
    # PRECHANGE_MATCH=control), are checked for unexpected high-or-above findings.
    MATCH_FLAG=""
    if [ "$MODE" = control ] || [ "${PRECHANGE_MATCH:-}" = control ]; then MATCH_FLAG="--control"; fi
    # shellcheck disable=SC2086 # MATCH_FLAG is empty or one flag
    PRECHANGE="$("$KP_PY" "$SCENARIO_TOOL" match-findings "$RUN_DIR/findings.json" "$SCN_DIR/scenario.yaml" $MATCH_FLAG | tr -d '\r')" ||
      PRECHANGE='{"status":"match_error"}'
    log "pre-change ground truth: $PRECHANGE"
  else
    rm -f "$RUN_DIR/findings.json.tmp"
    emit_event "$EVENTS" analyze_failed "exit_code:=$arc" "log=logs/analyze.log"
    PRECHANGE="{\"status\":\"analyze_failed\",\"exit_code\":$arc}"
    log "kubepulse analyze exited $arc (see logs/analyze.log); recorded analyze_failed and continuing"
  fi
else
  emit_event "$EVENTS" analyze_failed "reason=cli_not_found"
  PRECHANGE='{"status":"analyze_failed","reason":"cli_not_found"}'
  log "kubepulse CLI not found (PATH, KUBEPULSE_CLI or uv + core/); recorded analyze_failed"
fi

if [ -f "$SCN_DIR/collect.sh" ]; then
  run_logged collect-pre bash "$SCN_DIR/collect.sh" "$RUN_DIR/artifacts/pre" || add_error collect_pre_failed
fi

# ------------------------------------------------------------------ 5. the real upgrade, polled
T_UPGRADE_START="$(utc_now)"
upgrade_t0=$SECONDS
log "real upgrade $K8S_FROM -> $K8S_TO (testbed/vm/upgrade.sh --steps-only; logs/upgrade.log)"
bash "$KP_ROOT/testbed/vm/upgrade.sh" --run-dir "$RUN_DIR" --steps-only >"$RUN_DIR/logs/upgrade.log" 2>&1 &
UPGRADE_PID=$!
upgrade_done=false
deadline=""
observe_until=""
consecutive_errors=0
recovered=false
while :; do
  if [ "$upgrade_done" = false ] && ! kill -0 "$UPGRADE_PID" 2>/dev/null; then
    wait "$UPGRADE_PID"
    UPGRADE_RC=$?
    UPGRADE_PID=""
    upgrade_done=true
    T_UPGRADE_END="$(utc_now)"
    deadline=$((SECONDS + IMPACT_TIMEOUT_S))
    log "upgrade finished (exit $UPGRADE_RC) after $((SECONDS - upgrade_t0))s; observing for ${IMPACT_TIMEOUT_S}s more"
    [ "$UPGRADE_RC" -eq 0 ] || add_error upgrade_failed
  fi
  if [ "$upgrade_done" = false ] && [ $((SECONDS - upgrade_t0)) -ge "$UPGRADE_TIMEOUT_S" ]; then
    fatal upgrade_timeout "the upgrade did not finish within ${UPGRADE_TIMEOUT_S}s (logs/upgrade.log)"
  fi
  probe post
  FINAL_STATE="$V_STATE"
  case "$V_RC" in
    0 | 10 | 11)
      consecutive_errors=0
      LAST_PROBE_OK=true
      ;;
    *)
      LAST_PROBE_OK=false
      consecutive_errors=$((consecutive_errors + 1))
      if [ "$consecutive_errors" -ge "$MAX_PROBE_ERRORS" ]; then
        fatal verify_errors "verify.sh failed $MAX_PROBE_ERRORS times in a row (logs/verify.log)"
      fi
      ;;
  esac
  if [ "$V_RC" -eq 10 ] && [ "$IMPACT_OBSERVED" = false ]; then
    IMPACT_OBSERVED=true
    T_IMPACT="$V_TS"
    IMPACT_LATENCY_S=$((SECONDS - upgrade_t0))
    emit_event "$EVENTS" impact ${V_TS:+"ts=$V_TS"} "metric=${V_METRIC:-verify}" "value:=$V_VALUE" "latency_s:=$IMPACT_LATENCY_S" "latency_basis=upgrade_start"
    log "impact observed ${IMPACT_LATENCY_S}s after the upgrade started"
    observe_until=$((SECONDS + POST_IMPACT_OBSERVE_S))
  elif [ "$V_RC" -eq 0 ] && [ "$IMPACT_OBSERVED" = true ] && [ "$recovered" = false ]; then
    recovered=true
    emit_event "$EVENTS" recover ${V_TS:+"ts=$V_TS"} "value:=$V_VALUE"
  fi
  if [ "$upgrade_done" = true ]; then
    if [ "$IMPACT_OBSERVED" = true ] && [ "$SECONDS" -ge "$observe_until" ]; then break; fi
    if [ "$SECONDS" -ge "$deadline" ]; then break; fi
  fi
  sleep "$POLL_INTERVAL_S"
done
if [ "$upgrade_done" = false ]; then
  log "waiting for the upgrade to finish"
  wait "$UPGRADE_PID"
  UPGRADE_RC=$?
  UPGRADE_PID=""
  T_UPGRADE_END="$(utc_now)"
  [ "$UPGRADE_RC" -eq 0 ] || add_error upgrade_failed
fi
if [ "$IMPACT_OBSERVED" = false ]; then
  emit_event "$EVENTS" no_impact "window_s:=$IMPACT_TIMEOUT_S" "probes:=$PROBES" "final_state=$FINAL_STATE" "window_basis=after the last upgrade step"
  log "no impact during the upgrade and ${IMPACT_TIMEOUT_S}s after it"
fi

# ------------------------------------------------------------------ 6. evidence after, snapshot-post
if [ -f "$SCN_DIR/collect.sh" ]; then
  run_logged collect-post bash "$SCN_DIR/collect.sh" "$RUN_DIR/artifacts/post" || add_error collect_post_failed
fi
run_logged snapshot-post t2_snapshot "$RUN_DIR/snapshot-post" "$RUN_DIR/artifacts/nodefacts-post.jsonl" ||
  add_error snapshot_post_failed

# ------------------------------------------------------------------ 7. result (teardown runs in finish)
write_result
exit 0
