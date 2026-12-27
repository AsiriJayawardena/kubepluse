#!/usr/bin/env bash
# scenarios/run.sh: run one scenario (fault or control) and write the run directory
# results/scenarios/<slug>/<run-id>/ (docs/specs/data-formats.md section 7).
#
# usage: scenarios/run.sh <scenario-dir> [--control] [--keep-cluster] [--run-id ID]
#                         [--with-kubepulse] [--baselines] [--reuse-cluster] [--check]
#
#   --control         run control.sh instead of inject.sh (impact is never expected)
#   --keep-cluster    skip cleanup, to investigate a failed run (then delete it yourself)
#   --run-id ID       run directory name (default <UTC timestamp>-<fault|control>)
#   --with-kubepulse  copy everything the in-cluster KubePulse recorded (detections, incidents,
#                     rollouts, series, self-metrics) into artifacts/runtime-export/ before the
#                     cleanup; needs KUBEPULSE_DASHBOARD_TOKEN. The offline analysis still runs
#   --baselines       Pluto, kubent and kubepug against the live cluster (Phase 1; skipped for now)
#   --reuse-cluster   development only: allow an existing cluster; the run is marked not reportable
#   --check           validate the scenario directory without touching a cluster, then exit
#
# Timeline (fault-scenario skill): setup -> manifest.json -> snapshot-pre/ -> [baselines] ->
# analyze -> baseline verify -> collect (artifacts/pre) -> steps.sh (concurrent; first when
# scenario.env sets ACTION_ON_EVENT) + inject or control -> poll verify.sh until impact or
# timeout -> collect (artifacts/post) -> [recover.sh] -> snapshot-post/ -> result.json -> cleanup.
#
# Optional scenario files read by the runner: recover.sh (restore the fault and observe recovery,
# for example the S15 node restart) and ground-truth.json, written by the scenario into the run
# directory (scenario-specific ground-truth checks), which result.json embeds as `ground_truth`.
#
# Tier 2 scenarios (scenario.env sets TIER=2: S9, S10, S13) run real kubeadm upgrades on VMs
# (testbed/vm/). --check validates them here; a run is handed to scenarios/run-t2.sh.
set -uo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")/.." && pwd)/testbed/lib.sh"
KP_LOG_TAG=run
SCENARIO_TOOL="$KP_ROOT/scenarios/lib/scenario_tool.py"

usage() {
  sed -n '2,28p' "$KP_ROOT/scenarios/run.sh" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}

# ------------------------------------------------------------------ arguments
SCN_ARG=""
MODE=fault
KEEP=false
RUN_ID=""
WITH_KP=false
BASELINES=false
REUSE=false
CHECK_ONLY=false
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
    --with-kubepulse) WITH_KP=true ;;
    --baselines) BASELINES=true ;;
    --reuse-cluster) REUSE=true ;;
    --check) CHECK_ONLY=true ;;
    -h | --help) usage 0 ;;
    -*) die "unknown option $1 (see --help)" ;;
    *)
      [ -z "$SCN_ARG" ] || die "only one scenario directory, got '$SCN_ARG' and '$1'"
      SCN_ARG="$1"
      ;;
  esac
  shift
done
[ -n "$SCN_ARG" ] || usage 2
[ -d "$SCN_ARG" ] || [ -d "$KP_ROOT/$SCN_ARG" ] || die "no such scenario directory: $SCN_ARG"
[ -d "$SCN_ARG" ] || SCN_ARG="$KP_ROOT/$SCN_ARG"
SCN_DIR="$(kp_abspath "$SCN_ARG")" || die "cannot resolve $SCN_ARG"
SLUG="$(basename "$SCN_DIR")"
if [ -n "$RUN_ID" ]; then
  case "$RUN_ID" in
    *[!A-Za-z0-9._-]* | .*) die "invalid --run-id '$RUN_ID' (letters, digits, '.', '_', '-')" ;;
  esac
fi

# ------------------------------------------------------------------ scenario contract
check_contract() {
  local f missing="" problems=0
  [ -n "${KP_PY:-}" ] || die "no working Python 3.8+ found (tried python3, python, py)"
  for f in scenario.yaml scenario.env setup.sh inject.sh control.sh verify.sh README.md; do
    [ -f "$SCN_DIR/$f" ] || missing="$missing $f"
  done
  [ -z "$missing" ] || die "$SLUG is missing required files:$missing"
  for f in "$SCN_DIR"/*.sh; do
    [ -f "$f" ] || continue
    bash -n "$f" || problems=$((problems + 1))
  done
  [ "$problems" -eq 0 ] || die "$SLUG: $problems script(s) have syntax errors"
  "$KP_PY" "$SCENARIO_TOOL" check-yaml "$SCN_DIR/scenario.yaml" || die "$SLUG/scenario.yaml does not meet the contract"
  (
    set +u
    # shellcheck source=/dev/null
    . "$SCN_DIR/scenario.env"
    for v in SCENARIO_ID PROFILE TARGET_VERSION IMPACT_TIMEOUT_S POLL_INTERVAL_S EXPECT_IMPACT; do
      eval "val=\${$v:-}"
      # shellcheck disable=SC2154 # val is set by eval
      [ -n "$val" ] || die "$SLUG/scenario.env does not set $v"
    done
    case "$IMPACT_TIMEOUT_S$POLL_INTERVAL_S" in *[!0-9]*) die "$SLUG/scenario.env: IMPACT_TIMEOUT_S and POLL_INTERVAL_S must be integers" ;; esac
    case "$EXPECT_IMPACT" in true | false) ;; *) die "$SLUG/scenario.env: EXPECT_IMPACT must be true or false" ;; esac
    if [ "${TIER:-1}" = 2 ]; then
      check_contract_tier2
    else
      [ -f "$KP_ROOT/testbed/profiles/$PROFILE.env" ] || die "$SLUG/scenario.env: unknown profile $PROFILE"
    fi
  ) || exit 1
}

# check_contract_tier2: Tier 2 settings (runs in check_contract's subshell, after scenario.env).
# The VM recipe's pins must cover the scenario: Kubernetes binaries for both versions and the
# Calico operator manifests; the versions must match CURRENT_VERSION and TARGET_VERSION.
check_contract_tier2() {
  local v b minor
  [ "$PROFILE" = tier2-vm ] || die "$SLUG/scenario.env: Tier 2 scenarios use PROFILE=tier2-vm (got $PROFILE)"
  [ -f "$KP_ROOT/testbed/vm/vm.env" ] || die "testbed/vm/vm.env is missing"
  for v in K8S_FROM K8S_TO T2_NAME T2_WORKERS CURRENT_VERSION CALICO_VERSION; do
    eval "val=\${$v:-}"
    [ -n "$val" ] || die "$SLUG/scenario.env does not set $v (Tier 2)"
  done
  case "$T2_NAME" in '' | -* | *- | *[!a-z0-9-]*) die "$SLUG/scenario.env: invalid T2_NAME '$T2_NAME'" ;; esac
  case "$T2_WORKERS" in '' | *[!0-9]*) die "$SLUG/scenario.env: T2_WORKERS must be a number" ;; esac
  for v in "$K8S_FROM" "$K8S_TO"; do
    case "$v" in v1.[0-9]*.[0-9]*) ;; *) die "$SLUG/scenario.env: version '$v' must look like v1.NN.P" ;; esac
    for b in kubeadm kubelet kubectl; do
      awk -v n="$b-$v-linux-amd64" '$2 == n && length($1) == 64 {found = 1} END {exit found ? 0 : 1}' \
        "$KP_ROOT/testbed/vm/k8s-binaries.sha256" || die "$SLUG: no pinned sha256 for $b $v in testbed/vm/k8s-binaries.sha256"
    done
  done
  minor="$(printf '%s' "${K8S_FROM#v}" | cut -d. -f1-2)"
  [ "$minor" = "$CURRENT_VERSION" ] || die "$SLUG/scenario.env: K8S_FROM $K8S_FROM is not CURRENT_VERSION $CURRENT_VERSION"
  minor="$(printf '%s' "${K8S_TO#v}" | cut -d. -f1-2)"
  [ "$minor" = "$TARGET_VERSION" ] || die "$SLUG/scenario.env: K8S_TO $K8S_TO is not TARGET_VERSION $TARGET_VERSION"
  [ -n "$(calico_pin "tigera-operator-$CALICO_VERSION.yaml")" ] || die "$SLUG: tigera-operator-$CALICO_VERSION.yaml is not pinned in testbed/assets/calico/checksums.sha256"
  case "$CALICO_VERSION" in
    v3.2[0-9].*) ;;
    *) [ -n "$(calico_pin "operator-crds-$CALICO_VERSION.yaml")" ] || die "$SLUG: operator-crds-$CALICO_VERSION.yaml is not pinned (Calico 3.30 and later ship the CRDs separately)" ;;
  esac
}
check_contract
if [ "$CHECK_ONLY" = true ]; then
  log "$SLUG: scenario directory meets the contract (no cluster touched)"
  exit 0
fi
case "$SLUG" in
  _*) die "$SLUG is a template; copy it to scenarios/S<N>-<slug>/ first" ;;
esac

# ------------------------------------------------------------------ Tier 2: hand over to run-t2.sh
if [ "$(set +u; . "$SCN_DIR/scenario.env" >/dev/null 2>&1; printf '%s' "${TIER:-1}")" = 2 ]; then
  [ "$WITH_KP" = false ] || die "$SLUG is a Tier 2 scenario: --with-kubepulse is not available there yet (KubePulse on the VMs needs its own plan)"
  [ "$BASELINES" = false ] || die "$SLUG is a Tier 2 scenario: --baselines is not available there"
  set -- "$SCN_DIR"
  [ "$MODE" = fault ] || set -- "$@" --control
  [ "$KEEP" = false ] || set -- "$@" --keep-cluster
  [ "$REUSE" = false ] || set -- "$@" --reuse-cluster
  [ -z "$RUN_ID" ] || set -- "$@" --run-id "$RUN_ID"
  exec bash "$KP_ROOT/scenarios/run-t2.sh" "$@"
fi

# ------------------------------------------------------------------ load
# shellcheck source=/dev/null
. "$SCN_DIR/scenario.env"
POST_IMPACT_OBSERVE_S="${POST_IMPACT_OBSERVE_S:-0}"
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
require_cmd docker
docker_daemon_up || die "the Docker daemon is not reachable"
if [ "$MODE" = fault ]; then IMPACT_EXPECTED="$EXPECT_IMPACT"; else IMPACT_EXPECTED=false; fi
FRESH=true
if kind_cluster_exists; then
  if [ "$REUSE" = true ]; then
    FRESH=false
    warn "reusing existing cluster $CLUSTER_NAME (--reuse-cluster): this run is not reportable"
  else
    die "cluster $CLUSTER_NAME already exists. Reported runs start on a fresh cluster: run 'make testbed-down PROFILE=$PROFILE' first (or --reuse-cluster for development)."
  fi
fi

[ -n "$RUN_ID" ] || RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$MODE"
RUN_DIR="$KP_ROOT/results/scenarios/$SLUG/$RUN_ID"
[ ! -e "$RUN_DIR" ] || die "run directory exists: $RUN_DIR (choose another --run-id)"
mkdir -p "$RUN_DIR/logs" "$RUN_DIR/artifacts" || die "cannot create $RUN_DIR"
EVENTS="$RUN_DIR/events.jsonl"
VERIFY="$RUN_DIR/verify.jsonl"
exec 2> >(tee -a "$RUN_DIR/runner.log" >&2)
export KP_RUN_DIR="$RUN_DIR" KP_EVENTS="$EVENTS" KP_MODE="$MODE"
log "run $SLUG/$RUN_ID ($MODE) on $KCTX; artifacts in $RUN_DIR"

# ------------------------------------------------------------------ state and finish
ERRORS=""
add_error() {
  ERRORS="$ERRORS${ERRORS:+,}\"$1\""
  warn "run error: $1"
}
FATAL=false
T_INJECT=""
T_IMPACT=""
IMPACT_LATENCY_S=""
IMPACT_OBSERVED=false
FINAL_STATE=""
PROBES=0
PRECHANGE='{"status":"not_run"}'
RESULT_WRITTEN=false
STEPS_PID=""

# BEGIN not_reportable_reason (tested by testbed/tests/run.sh, which extracts this function)
# Prints why the run is not reportable, or nothing when it is. A run is reportable only when it ran on a
# fresh cluster, recorded no error, and its last verify probe worked (the impact window was fully observed).
LAST_PROBE_OK=false
not_reportable_reason() {
  if [ "$FRESH" != true ]; then
    printf 'reused cluster (--reuse-cluster)'
  elif [ -n "$ERRORS" ]; then
    printf 'run recorded errors: %s' "$ERRORS" | tr -d '"'
  elif [ "$LAST_PROBE_OK" != true ]; then
    printf 'impact window not fully observed: the last verify probe failed or none ran'
  fi
}
# END not_reportable_reason

write_result() {
  local pass=false json t_inject=t_inject:=null t_impact=t_impact:=null final_state=final_state:=null
  local reason reportable=true nr_reason=not_reportable_reason:=null
  reason="$(not_reportable_reason)"
  if [ -n "$reason" ]; then
    reportable=false
    nr_reason="not_reportable_reason=$reason"
  fi
  if [ "$FATAL" = false ] && [ "$IMPACT_OBSERVED" = "$IMPACT_EXPECTED" ]; then pass=true; fi
  [ -z "$T_INJECT" ] || t_inject="t_inject=$T_INJECT"
  [ -z "$T_IMPACT" ] || t_impact="t_impact=$T_IMPACT"
  [ -z "$FINAL_STATE" ] || final_state="final_state=$FINAL_STATE"
  # Scenario-specific ground truth (for example the incident checks of S14 and S15), when the
  # scenario wrote one. It is reported next to `pass`, which stays the impact check. It is merged in
  # from the file below, not passed as an argument: the runtime scenarios' ground truth can exceed
  # the Windows command-line limit (32,767 characters; S4 token-fault-2 wrote 38.5 KB, 2026-12-22).
  local ground_truth="ground_truth:=null"
  json="$(kp_py "$KP_JSON_PY" object --pretty \
    "scenario=$SCENARIO_ID" "slug=$SLUG" "mode=$MODE" "run_id=$RUN_ID" \
    "impact_observed:=$IMPACT_OBSERVED" "impact_expected:=$IMPACT_EXPECTED" "pass:=$pass" \
    "$t_inject" "$t_impact" "impact_latency_s:=${IMPACT_LATENCY_S:-null}" \
    "impact_timeout_s:=$IMPACT_TIMEOUT_S" "$final_state" "probes:=$PROBES" \
    "prechange:=$PRECHANGE" "errors:=[$ERRORS]" "fresh_cluster:=$FRESH" \
    "reportable:=$reportable" "$nr_reason" "$ground_truth" \
    "cluster_kept:=$KEEP" "written_at=$(utc_now)")" || json=""
  if [ -n "$json" ] && [ -f "$RUN_DIR/ground-truth.json" ] && kp_py "$KP_JSON_PY" check-json "$RUN_DIR/ground-truth.json" 2>/dev/null; then
    json="$(printf '%s\n' "$json" | kp_py -c '
import json, sys
result = json.load(sys.stdin)
with open(sys.argv[1], "r", encoding="utf-8") as fh:
    result["ground_truth"] = json.load(fh)
sys.stdout.write(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
' "$(kp_native_path "$RUN_DIR/ground-truth.json")")" || json=""
  fi
  if [ -n "$json" ]; then
    printf '%s\n' "$json" >"$RUN_DIR/result.json"
  else
    warn "could not encode result.json"
  fi
  RESULT_WRITTEN=true
  PASS="$pass"
}

finish() {
  local rc=$?
  trap - EXIT INT TERM
  if [ -n "$STEPS_PID" ]; then kill "$STEPS_PID" 2>/dev/null || true; fi
  [ "$RESULT_WRITTEN" = true ] || {
    [ "$rc" -eq 0 ] || FATAL=true
    write_result
  }
  if [ "$KEEP" = true ]; then
    log "--keep-cluster: $CLUSTER_NAME left running. Inspect with 'kubectl --context $KCTX ...', then delete it: make testbed-down PROFILE=$PROFILE"
  else
    log "cleanup"
    if [ -f "$SCN_DIR/cleanup.sh" ]; then
      bash "$SCN_DIR/cleanup.sh" >"$RUN_DIR/logs/cleanup.log" 2>&1 || warn "cleanup.sh failed (see logs/cleanup.log); run 'make testbed-down PROFILE=$PROFILE'"
    else
      bash "$KP_ROOT/testbed/down.sh" "$PROFILE" >"$RUN_DIR/logs/cleanup.log" 2>&1 || warn "testbed/down.sh failed (see logs/cleanup.log)"
    fi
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

# run_logged NAME CMD...: run CMD with its output in logs/NAME.log (and on stderr).
run_logged() {
  local name="$1" rc
  shift
  "$@" 2>&1 | tee "$RUN_DIR/logs/$name.log" >&2
  rc=${PIPESTATUS[0]}
  return "$rc"
}

# ------------------------------------------------------------------ 1. setup
emit_event "$EVENTS" setup_start "scenario=$SCENARIO_ID" "mode=$MODE" "run_id=$RUN_ID"
setup_t0=$SECONDS
run_logged setup bash "$SCN_DIR/setup.sh" || fatal setup_failed "setup.sh failed (logs/setup.log)"
emit_event "$EVENTS" setup_done "duration_s:=$((SECONDS - setup_t0))"

# ------------------------------------------------------------------ 2. manifest
testbed_json="$KP_ROOT/results/testbed/$CLUSTER_NAME.json"
testbed_doc="null"
[ -f "$testbed_json" ] && testbed_doc="$(tr -d '\r' <"$testbed_json")"
node_image_id="$(kp_py "$KP_JSON_PY" get "$testbed_json" node_image_id "" 2>/dev/null | tr -d '\r')" || node_image_id=""
write_manifest "$RUN_DIR/manifest.json" \
  "scenario=$SCENARIO_ID" "slug=$SLUG" "mode=$MODE" "run_id=$RUN_ID" "seed:=${SEED:-null}" \
  "fresh_cluster:=$FRESH" "node_image_id=$node_image_id" "testbed:=$testbed_doc" \
  "images.probe=${PROBE_IMAGE:-}" "images.extra=${EXTRA_IMAGES:-}" "images.node=$KIND_IMAGE" \
  "scenario_yaml_sha256=$(kp_sha256 "$SCN_DIR/scenario.yaml")" \
  "settings.target_version=$TARGET_VERSION" "settings.variant=${SCENARIO_VARIANT:-}" "settings.impact_timeout_s:=$IMPACT_TIMEOUT_S" \
  "settings.poll_interval_s:=$POLL_INTERVAL_S" "settings.post_impact_observe_s:=$POST_IMPACT_OBSERVE_S" \
  "settings.warmup_s:=${KP_WARMUP_S:-0}" "settings.background_load:=${KP_BACKGROUND_LOAD:-0}" \
  "settings.detect_window_s:=${DETECT_WINDOW_S:-null}" \
  "settings.analyze_args=${ANALYZE_ARGS:-}" "settings.expect_impact:=$EXPECT_IMPACT" "settings.healthy_min=${HEALTHY_MIN:-}" "settings.impacted_below=${IMPACTED_BELOW:-}" \
  "flags.with_kubepulse:=$WITH_KP" "flags.baselines:=$BASELINES" "flags.keep_cluster:=$KEEP" ||
  add_error manifest_failed

# ------------------------------------------------------------------ 3. snapshot-pre
take_snapshot() { # dir-name
  local out="$RUN_DIR/$1"
  if [ ! -f "$KP_ROOT/testbed/snapshot.py" ]; then
    warn "testbed/snapshot.py not found; no $1"
    return 3
  fi
  run_logged "$1" "$KP_PY" "$KP_ROOT/testbed/snapshot.py" --context "$KCTX" --kind-cluster "$CLUSTER_NAME" --out "$out"
}
if take_snapshot snapshot-pre; then
  snap_id="$(kp_py "$KP_JSON_PY" get "$RUN_DIR/snapshot-pre/meta.json" id "" | tr -d '\r')"
  emit_event "$EVENTS" snapshot_pre "ok:=true" "snapshot_id=$snap_id" "dir=snapshot-pre"
  SNAPSHOT_OK=true
else
  emit_event "$EVENTS" snapshot_pre "ok:=false" "error=snapshot_failed"
  add_error snapshot_pre_failed
  SNAPSHOT_OK=false
fi

# ------------------------------------------------------------------ 4. baselines (Phase 1)
if [ "$BASELINES" = true ]; then
  log "--baselines: Pluto, kubent and kubepug runs arrive in Phase 1 (E1); skipped"
fi

# ------------------------------------------------------------------ 5. analysis
# find_cli: how to run the CLI: KUBEPULSE_CLI (a command word without spaces in paths),
# `kubepulse` on PATH, or `uv run kubepulse` inside core/.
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
run_cli() { # args...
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
  # ANALYZE_ARGS (scenario.env) adds per-scenario flags, e.g. --include-readiness.
  # shellcheck disable=SC2086 # ANALYZE_ARGS is a list of flags without spaces inside a flag
  run_cli analyze --snapshot "$RUN_DIR/snapshot-pre" --target "$TARGET_VERSION" --format json ${ANALYZE_ARGS:-} \
    >"$RUN_DIR/findings.json.tmp" 2>"$RUN_DIR/logs/analyze.log"
  arc=$?
  # analyze exits 0 (nothing high or above) or 3 (a high or critical finding); both are successful runs.
  if { [ "$arc" -eq 0 ] || [ "$arc" -eq 3 ]; } &&
    kp_py "$KP_JSON_PY" check-json "$RUN_DIR/findings.json.tmp" --require findings 2>>"$RUN_DIR/logs/analyze.log"; then
    mv -f "$RUN_DIR/findings.json.tmp" "$RUN_DIR/findings.json"
    nfind="$(kp_py "$KP_JSON_PY" get "$RUN_DIR/findings.json" findings | kp_py -c 'import json,sys; print(len(json.load(sys.stdin)))' | tr -d '\r')"
    emit_event "$EVENTS" analyze_done "findings:=${nfind:-null}"
    # control runs, and variants whose upgrade the expected findings are not about (scenario.env
    # PRECHANGE_MATCH=control): no high-or-above finding besides those in control.expected_findings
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

# ------------------------------------------------------------------ verify helper
# probe PHASE: run verify.sh once, append its line to verify.jsonl, and set V_RC, V_STATE,
# V_TS, V_VALUE and V_METRIC.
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

# ------------------------------------------------------------------ 6. baseline verify
healthy=false
for attempt in 1 2 3; do
  probe baseline
  if [ "$V_RC" -eq 0 ]; then
    healthy=true
    break
  fi
  [ "$attempt" -lt 3 ] && sleep "$POLL_INTERVAL_S"
done
[ "$healthy" = true ] || fatal baseline_not_healthy "verify.sh is not healthy before the action (state $V_STATE)"

# ------------------------------------------------------------------ 7. evidence before
if [ -f "$SCN_DIR/collect.sh" ]; then
  run_logged collect-pre bash "$SCN_DIR/collect.sh" "$RUN_DIR/artifacts/pre" || add_error collect_pre_failed
fi

# ------------------------------------------------------------------ 8. steps + action
# BEGIN wait_action_point (tested by testbed/tests/run.sh, which extracts this function)
# wait_action_point EVENT TIMEOUT_S: 0 once steps.sh has written EVENT to $EVENTS; 1 when it exited
# without it or TIMEOUT_S passed.
wait_action_point() {
  local t0=$SECONDS alive=true
  while :; do
    kill -0 "$STEPS_PID" 2>/dev/null || alive=false
    if grep -q "\"event\":[[:space:]]*\"$1\"" "$EVENTS" 2>/dev/null; then return 0; fi
    if [ "$alive" = false ] || [ $((SECONDS - t0)) -ge "$2" ]; then return 1; fi
    sleep 1
  done
}
# END wait_action_point
if [ -f "$SCN_DIR/steps.sh" ]; then
  if [ -n "${ACTION_ON_EVENT:-}" ]; then
    log "starting steps.sh; the $MODE action waits for its event $ACTION_ON_EVENT"
  else
    log "starting steps.sh (concurrent with the $MODE action)"
  fi
  bash "$SCN_DIR/steps.sh" "$EVENTS" >"$RUN_DIR/logs/steps.log" 2>&1 &
  STEPS_PID=$!
  if [ -n "${ACTION_ON_EVENT:-}" ]; then
    wait_action_point "$ACTION_ON_EVENT" "${ACTION_WAIT_S:-900}" ||
      fatal steps_no_action_point "steps.sh did not reach $ACTION_ON_EVENT within ${ACTION_WAIT_S:-900}s (logs/steps.log)"
  fi
fi
if [ "$MODE" = fault ]; then ACTION_SCRIPT=inject.sh; else ACTION_SCRIPT=control.sh; fi
T_INJECT="$(utc_now)"
inject_t0=$SECONDS
log "$MODE action: $ACTION_SCRIPT"
run_logged inject bash "$SCN_DIR/$ACTION_SCRIPT"
irc=$?
emit_event "$EVENTS" inject "ts=$T_INJECT" "action=$MODE" "script=$ACTION_SCRIPT" "exit_code:=$irc" "ts_end=$(utc_now)"
[ "$irc" -eq 0 ] || fatal inject_failed "$ACTION_SCRIPT exited $irc (logs/inject.log)"

# ------------------------------------------------------------------ 9. poll
deadline=$((inject_t0 + IMPACT_TIMEOUT_S))
consecutive_errors=0
observe_until=""
recovered=false
while :; do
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
      if [ "$consecutive_errors" -ge 5 ]; then
        fatal verify_errors "verify.sh failed 5 times in a row (logs/verify.log)"
      fi
      ;;
  esac
  if [ "$V_RC" -eq 10 ] && [ "$IMPACT_OBSERVED" = false ]; then
    IMPACT_OBSERVED=true
    T_IMPACT="$V_TS"
    IMPACT_LATENCY_S=$((SECONDS - inject_t0))
    emit_event "$EVENTS" impact ${V_TS:+"ts=$V_TS"} "metric=${V_METRIC:-verify}" "value:=$V_VALUE" "latency_s:=$IMPACT_LATENCY_S"
    log "impact observed ${IMPACT_LATENCY_S}s after the action"
    if [ "$POST_IMPACT_OBSERVE_S" -gt 0 ]; then
      observe_until=$((SECONDS + POST_IMPACT_OBSERVE_S))
    else
      break
    fi
  elif [ "$V_RC" -eq 0 ] && [ "$IMPACT_OBSERVED" = true ] && [ "$recovered" = false ]; then
    recovered=true
    emit_event "$EVENTS" recover ${V_TS:+"ts=$V_TS"} "value:=$V_VALUE"
  fi
  if [ -n "$observe_until" ]; then
    [ "$SECONDS" -lt "$observe_until" ] || break
  elif [ "$SECONDS" -ge "$deadline" ]; then
    break
  fi
  sleep "$POLL_INTERVAL_S"
done
if [ "$IMPACT_OBSERVED" = false ]; then
  emit_event "$EVENTS" no_impact "window_s:=$IMPACT_TIMEOUT_S" "probes:=$PROBES" "final_state=$FINAL_STATE"
  log "no impact within ${IMPACT_TIMEOUT_S}s"
fi

if [ -n "$STEPS_PID" ]; then
  log "waiting for steps.sh"
  wait "$STEPS_PID" || add_error steps_failed
  STEPS_PID=""
fi

# ------------------------------------------------------------------ 10. evidence after
if [ -f "$SCN_DIR/collect.sh" ]; then
  run_logged collect-post bash "$SCN_DIR/collect.sh" "$RUN_DIR/artifacts/post" || add_error collect_post_failed
fi
# Optional: restore the fault and observe recovery (it may emit recover/remediation_applied and
# amend ground-truth.json). cleanup.sh still runs afterwards and must be idempotent.
if [ -f "$SCN_DIR/recover.sh" ]; then
  log "recover.sh"
  run_logged recover bash "$SCN_DIR/recover.sh" || add_error recover_failed
fi
take_snapshot snapshot-post || add_error snapshot_post_failed
if [ "$WITH_KP" = true ]; then
  log "--with-kubepulse: exporting what core recorded to artifacts/runtime-export/"
  run_logged runtime-export kp_py "$KP_ROOT/scenarios/lib/kpruntime.py" export --context "$KCTX" --run-dir "$(kp_native_path "$RUN_DIR")" ||
    add_error runtime_export_failed
fi

# ------------------------------------------------------------------ 11. result (cleanup runs in finish)
write_result
exit 0
