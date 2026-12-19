#!/usr/bin/env bash
# S14 recovery (runner step after collect-post; fault-scenario skill, "recover.sh").
# Fault A with an analysis: apply the rollback that KubePulse computed from the change record
# (artifacts/post/rollback-plan.json, written by the ground-truth check) to Deployment s14-web in
# this sandbox, then check that verify.sh is healthy again (docs/specs/scenarios.md, S14, "Analysis
# check"). The result amends the rollback_restores_verify check in <run>/ground-truth.json.
# Everything else: nothing to restore here; cleanup.sh removes the workload.
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S14-bad-image/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S14-recover
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"

RUN_DIR="$(kp_run_dir)"
PLAN="$RUN_DIR/artifacts/post/rollback-plan.json"
BODY="$RUN_DIR/artifacts/post/rollback-body.json"
if [ "${KP_MODE:-}" != fault ] || [ "$S14_VARIANT" != A ] || [ "$S14_APPLY_ROLLBACK" != 1 ]; then
  log "nothing to recover (mode ${KP_MODE:-standalone}, variant $S14_VARIANT, S14_APPLY_ROLLBACK=$S14_APPLY_ROLLBACK)"
  exit 0
fi
if [ ! -f "$PLAN" ] || [ ! -f "$BODY" ]; then
  log "no computed rollback to apply (no analysis rollback action: see ground-truth.json)"
  exit 0
fi

# Apply only what the scenario expects: a JSON patch on Deployment s14/s14-web.
IFS="$(printf '\t')" read -r api kind ns name change_id <<EOF
$(kp_py "$KP_JSON_PY" fields "$(kp_native_path "$PLAN")" patch.target.apiVersion patch.target.kind patch.target.namespace patch.target.name change_id | tr -d '\r')
EOF
fmt="$(kp_py "$KP_JSON_PY" get "$(kp_native_path "$PLAN")" patch.format "" | tr -d '\r')"
if [ "$fmt" != json-patch ] || [ "$api" != apps/v1 ] || [ "$kind" != Deployment ] || [ "$ns" != "$S14_NAMESPACE" ] || [ "$name" != "$S14_DEPLOYMENT" ]; then
  kpcore amend --run-dir "$RUN_DIR" --id rollback_restores_verify --status fail \
    --detail "refused to apply: the computed rollback targets $fmt $api $kind $ns/$name, not json-patch apps/v1 Deployment $S14_NAMESPACE/$S14_DEPLOYMENT" >/dev/null
  die "unexpected rollback target $fmt $api $kind $ns/$name"
fi
log "applying KubePulse's computed rollback of change $change_id to $ns/$name in sandbox $KCTX (json-patch from the analysis)"
if ! kc -n "$S14_NAMESPACE" patch "deployment.apps/$S14_DEPLOYMENT" --type=json --patch-file "$(kp_native_path "$BODY")"; then
  kpcore amend --run-dir "$RUN_DIR" --id rollback_restores_verify --status fail --detail "kubectl patch with the computed rollback failed" >/dev/null
  exit 1
fi
emit_event "$RUN_DIR/events.jsonl" remediation_applied "source=incident_analysis" "change_id=$change_id" \
  "target=$api/$kind/$ns/$name" "patch=artifacts/post/rollback-body.json"
t0=$SECONDS
verify_healthy() { bash "$SCENARIO_DIR/verify.sh" >"$RUN_DIR/artifacts/post/verify-after-rollback.json" 2>/dev/null; }
if wait_until 180 5 verify_healthy; then
  emit_event "$RUN_DIR/events.jsonl" recover "after=rollback" "latency_s:=$((SECONDS - t0))"
  kpcore amend --run-dir "$RUN_DIR" --id rollback_restores_verify --status pass \
    --detail "the computed rollback (change $change_id) applied; verify.sh healthy $((SECONDS - t0)) s later" >/dev/null
  log "verify.sh healthy $((SECONDS - t0)) s after the rollback"
else
  kpcore amend --run-dir "$RUN_DIR" --id rollback_restores_verify --status fail \
    --detail "the computed rollback (change $change_id) applied, but verify.sh was not healthy within 180 s" >/dev/null
  warn "verify.sh not healthy within 180 s of the rollback"
fi
