#!/usr/bin/env bash
# experiments/e3/snapshots.sh: take the stored cluster of each case from a live kind cluster, never by hand.
# For an upgrade problem the snapshot shows the healthy cluster before the upgrade. For an everyday failure it
# shows the cluster once verify.sh reports the failure.
#
# usage: experiments/e3/snapshots.sh [--replace] [--keep-cluster] <case>...
#
#   <case>            the id of a case (c09), or its directory
#   --replace         replace a snapshot that is already there. Without it the case is refused
#   --keep-cluster    leave the cluster, to look into a problem (then delete it yourself)
#
# Writes cases/<id>/snapshot/ (docs/specs/data-formats.md section 1) and cases/<id>/snapshot.json (where it
# comes from: versions, digests, git commit). Logs: .cache/e3-snapshots/<id>/.
# Exit codes: 0 every snapshot was taken, 1 one was not, 2 wrong arguments.
#
# The cluster has the name that lane 1 of scenarios/remediate.sh uses, so its nodes have the names that a fix
# meets when it is judged there. A cluster of that name that already exists is never touched.
set -euo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")/../.." && pwd)/testbed/lib.sh"
# shellcheck source=scenarios/lib/kpremediate.sh
. "$KP_ROOT/scenarios/lib/kpremediate.sh"
KP_LOG_TAG=snapshots

usage() {
  sed -n '2,17p' "$KP_ROOT/experiments/e3/snapshots.sh" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}
REPLACE=false
KEEP=false
CASES=""
while [ $# -gt 0 ]; do
  case "$1" in
    --replace) REPLACE=true ;;
    --keep-cluster) KEEP=true ;;
    -h | --help) usage 0 ;;
    -*) usage 2 ;;
    *) CASES="$CASES
$1" ;;
  esac
  shift
done
[ -n "$CASES" ] || usage 2

finish() {
  local rc=$?
  trap - EXIT INT TERM
  if [ "$KEEP" = true ]; then
    log "cluster $CLUSTER_NAME kept. Delete it with KP_CLUSTER_SUFFIX=$KP_CLUSTER_SUFFIX bash testbed/down.sh $PROFILE"
  else
    # A case with more than a cluster, such as a registry beside it, has a cleanup of its own.
    set -- bash "$KP_ROOT/testbed/down.sh" "$PROFILE"
    [ ! -f "$DIR/remediate/cleanup.sh" ] || set -- bash "$DIR/remediate/cleanup.sh"
    "$@" >"$WORK/logs/down.log" 2>&1 || {
      warn "$CLUSTER_NAME could not be deleted (${WORK#"$KP_ROOT"/}/logs/down.log)"
      [ "$rc" -ne 0 ] || rc=1
    }
  fi
  exit "$rc"
}

is_impacted() {
  local rc=0
  bash "$DIR/verify.sh" >>"$WORK/logs/verify.log" 2>&1 || rc=$?
  [ "$rc" -eq 10 ]
}

# hook NAME OWN: remediate/NAME when the case has one, else its own script OWN.
hook() { if [ -f "$DIR/remediate/$1" ]; then printf '%s\n' "$DIR/remediate/$1"; else printf '%s\n' "$DIR/$2"; fi; }

take() {
  local out moment
  DIR="$(rem_scenario_dir "$1")" || die "no such case: $1"
  ID="$(basename "$DIR")"
  case "$DIR" in */experiments/e3/cases/*) ;; *) die "$DIR is not a case of E3" ;; esac
  [ -f "$DIR/case.yaml" ] || die "$ID has no case.yaml"
  # shellcheck source=/dev/null
  . "$DIR/scenario.env"
  # A case that nothing repairs may have no hooks for the judge. Its cluster is shown as setup.sh leaves it.
  REM_TIMELINE=before_fault
  if [ -f "$DIR/remediate/remediate.env" ]; then
    # shellcheck source=/dev/null
    . "$DIR/remediate/remediate.env"
  fi
  out="$DIR/snapshot"
  [ ! -e "$out" ] || [ "$REPLACE" = true ] || die "$ID has a snapshot already; add --replace to take it again"

  export KP_CLUSTER_SUFFIX=fix1
  load_profile "$PROFILE"
  require_sandbox_context "$KCTX"
  require_cmd docker
  require_cmd kubectl
  docker_daemon_up || die "the Docker daemon is not reachable"
  ! kind_cluster_exists || die "cluster $CLUSTER_NAME exists already; it is left alone"

  WORK="$KP_ROOT/.cache/e3-snapshots/$ID"
  rm -rf "$WORK"
  mkdir -p "$WORK/logs" "$WORK/artifacts"
  chmod 700 "$WORK" 2>/dev/null || true
  export KUBECONFIG="$WORK/kubeconfig" KP_RUN_DIR="$WORK" KP_MODE=fault KP_WITHOUT_KUBEPULSE=1
  # A case whose files are shown to a second cluster needs only the first one here.
  export CASE_WITHOUT_TARGET=1
  trap finish EXIT
  trap 'exit 130' INT TERM

  log "$ID: setting up $CLUSTER_NAME (${WORK#"$KP_ROOT"/}/logs/setup.log)"
  bash "$(hook setup.sh setup.sh)" >"$WORK/logs/setup.log" 2>&1 ||
    die "the setup failed: $(grep -E 'ERROR|error' "$WORK/logs/setup.log" | tail -n 1 | cut -c1-300)"
  moment="healthy, before the change"
  if [ "$REM_TIMELINE" = after_fault ]; then
    log "$ID: making the change, then waiting up to ${IMPACT_TIMEOUT_S}s for the failure"
    bash "$(hook fault.sh inject.sh)" >"$WORK/logs/fault.log" 2>&1 || die "the change could not be made (logs/fault.log)"
    wait_until "$IMPACT_TIMEOUT_S" 5 is_impacted || die "verify.sh reported no failure within ${IMPACT_TIMEOUT_S}s"
    moment="after the change, once verify.sh reported the failure"
  fi

  log "$ID: taking the snapshot"
  "$KP_PY" "$KP_ROOT/testbed/snapshot.py" --context "$KCTX" --kind-cluster "$CLUSTER_NAME" --out "$WORK/snapshot" \
    >"$WORK/logs/snapshot.out" 2>"$WORK/logs/snapshot.log" || die "the snapshot failed (logs/snapshot.log)"
  write_manifest "$WORK/snapshot.json" "mode=e3-snapshot" "case=$ID" "moment=$moment" \
    "snapshot_id=$(kp_py "$KP_JSON_PY" get "$WORK/snapshot/meta.json" id "" | tr -d '\r')" \
    "images.probe=${PROBE_IMAGE:-}" "images.extra=${EXTRA_IMAGES:-}" "images.node=$KIND_IMAGE"
  rm -rf "$out"
  cp -R "$WORK/snapshot" "$out"
  cp "$WORK/snapshot.json" "$DIR/snapshot.json"
  log "$ID: $(tr -d '\r' <"$WORK/logs/snapshot.out" | tail -n 1)"
}

failed=""
while IFS= read -r name <&3; do
  [ -n "$name" ] || continue
  set +e
  (
    set -e
    take "$name"
  )
  rc=$?
  set -e
  [ "$rc" -ne 130 ] || exit 130
  [ "$rc" -eq 0 ] || failed="$failed $name"
done 3<<EOF2
$CASES
EOF2
[ -z "$failed" ] || die "no snapshot of:$failed"
log "check them: VIRTUAL_ENV= uv run --project core pytest -q experiments/tests/test_e3_cases.py -k snapshot"
