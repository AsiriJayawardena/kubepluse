#!/usr/bin/env bash
# testbed/up.sh <profile>: create (or reuse) the profile's kind cluster, install its CNI,
# wait for Ready nodes and CoreDNS, and write results/testbed/<cluster>.json.
#
# Contract: .claude/skills/kind-testbed/SKILL.md. Sandbox clusters only (kubepulse-*).
# Environment: KIND_BIN (kind binary), KP_ALLOW_UNPINNED=1 (accept unpinned downloads),
# UP_TIMEOUT_S (default 900, per wait).
set -euo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
KP_LOG_TAG=up

[ $# -eq 1 ] || die "usage: testbed/up.sh <profile>   (profiles: $(cd "$KP_ROOT/testbed/profiles" && ls ./*.env | sed 's|^\./||; s|\.env$||' | tr '\n' ' '))"
load_profile "$1"
require_sandbox_context "$KCTX"
require_cmd docker
require_cmd kubectl
docker_daemon_up || die "the Docker daemon is not reachable (start Docker Desktop or the docker service)"
check_kind_version
[ -f "$KIND_CONFIG" ] || die "kind config not found: $KIND_CONFIG"
TIMEOUT="${UP_TIMEOUT_S:-900}"

case "$KIND_IMAGE" in
  *@sha256:*) image_pinned=true ;;
  *)
    image_pinned=false
    warn "KIND_IMAGE $KIND_IMAGE is not pinned by digest. Runs on this cluster are not reproducible; pin it in testbed/profiles/$PROFILE.env from the kind release notes."
    ;;
esac

# ------------------------------------------------------------------ cluster
prev_ctx="$(kubectl config current-context 2>/dev/null | tr -d '\r')" || prev_ctx=""
restore_context() {
  # kind switches the current context to the new cluster; put the user's back.
  if [ -n "$prev_ctx" ] && [ "$prev_ctx" != "$KCTX" ]; then
    kubectl config use-context "$prev_ctx" >/dev/null 2>&1 &&
      log "restored your current kubectl context ($prev_ctx); scripts use --context $KCTX"
  fi
}

reused=false
if kind_cluster_exists; then
  reused=true
  log "cluster $CLUSTER_NAME exists; reusing it"
  if ! kubectl config get-contexts -o name 2>/dev/null | tr -d '\r' | grep -qx -- "$KCTX"; then
    log "context $KCTX missing from your kubeconfig; exporting it"
    kind_cmd export kubeconfig --name "$CLUSTER_NAME"
    restore_context
  fi
  running_image="$(docker inspect -f '{{.Config.Image}}' "$CLUSTER_NAME-control-plane" 2>/dev/null | tr -d '\r')" || running_image=""
  if [ -n "$running_image" ] && [ "$running_image" != "$KIND_IMAGE" ]; then
    warn "existing cluster runs $running_image, profile wants $KIND_IMAGE; run testbed/down.sh $PROFILE to recreate"
  fi
else
  log "creating kind cluster $CLUSTER_NAME (kind $KIND_VERSION, image $KIND_IMAGE)"
  kind_cmd create cluster --name "$CLUSTER_NAME" --image "$KIND_IMAGE" --config "$KIND_CONFIG"
  restore_context
fi
cluster_kubeconfig --refresh >/dev/null

# ------------------------------------------------------------------ CNI
operator_manifest_sha=""

# calico_operator_manifest VERSION: print the path of a verified tigera-operator.yaml.
calico_operator_manifest() {
  local v="$1" dir f got want sums
  dir="$KP_ROOT/.cache/calico/$v"
  f="$dir/tigera-operator.yaml"
  sums="$KP_ROOT/testbed/assets/calico/checksums.sha256"
  want="$(awk -v n="tigera-operator-$v.yaml" '$2 == n {print $1; exit}' "$sums" 2>/dev/null)" || want=""
  if [ ! -s "$f" ]; then
    mkdir -p "$dir"
    log "downloading tigera-operator.yaml for Calico $v"
    kp_curl -o "$f.part" "https://raw.githubusercontent.com/projectcalico/calico/$v/manifests/tigera-operator.yaml" ||
      { rm -f "$f.part"; die "download of tigera-operator.yaml ($v) failed"; }
    mv -f "$f.part" "$f"
  fi
  got="$(kp_sha256 "$f")"
  if [ -n "$want" ]; then
    [ "$got" = "$want" ] || { rm -f "$f"; die "tigera-operator.yaml ($v) checksum mismatch: want $want, got $got"; }
  elif [ "${KP_ALLOW_UNPINNED:-0}" = 1 ]; then
    warn "tigera-operator.yaml ($v) is not pinned (sha256 $got); add '$got  tigera-operator-$v.yaml' to testbed/assets/calico/checksums.sha256"
  else
    die "no pinned checksum for tigera-operator-$v.yaml in testbed/assets/calico/checksums.sha256 (sha256 $got). Add it after checking, or rerun with KP_ALLOW_UNPINNED=1."
  fi
  operator_manifest_sha="$got"
  printf '%s\n' "$f"
}

calico_available() {
  local s
  s="$(kc get tigerastatus calico -o jsonpath='{.status.conditions[?(@.type=="Available")].status}' 2>/dev/null)" || return 1
  [ "$s" = True ]
}

calico_diagnostics() {
  warn "Calico did not become Available; diagnostics follow (kind-testbed skill, Troubleshooting)"
  kc get tigerastatus 2>&1 | sed 's/^/  /' >&2 || true
  kc -n calico-system get pods -o wide 2>&1 | sed 's/^/  /' >&2 || true
  kc -n calico-system logs ds/calico-node -c calico-node --tail=50 2>&1 | sed 's/^/  /' >&2 || true
}

install_calico() {
  local manifest
  manifest="$(calico_operator_manifest "$CALICO_VERSION")"
  operator_manifest_sha="$(kp_sha256 "$manifest")"
  log "installing tigera-operator (Calico $CALICO_VERSION)"
  # Server-side apply: the CRD bundle is too large for client-side apply's annotation,
  # and unlike `kubectl create` it is idempotent when the cluster is reused.
  kc apply --server-side --force-conflicts -f "$manifest" >/dev/null
  kc -n tigera-operator rollout status deploy/tigera-operator --timeout="${TIMEOUT}s"
  kc wait --for condition=established --timeout=120s crd/installations.operator.tigera.io crd/tigerastatuses.operator.tigera.io
  log "applying Installation $(basename "$CALICO_INSTALLATION")"
  kc apply -f "$CALICO_INSTALLATION"
  log "waiting up to ${TIMEOUT}s for tigerastatus/calico Available"
  wait_until "$TIMEOUT" 10 calico_available || {
    calico_diagnostics
    die "Calico not Available after ${TIMEOUT}s"
  }
}

case "$CNI" in
  default) log "CNI: kindnet (bundled with the node image)" ;;
  calico) install_calico ;;
esac

# ------------------------------------------------------------------ readiness
log "waiting for all nodes Ready"
kc wait --for=condition=Ready nodes --all --timeout="${TIMEOUT}s"
kc -n kube-system rollout status deploy/coredns --timeout="${TIMEOUT}s"

# ------------------------------------------------------------------ record
out_dir="$KP_ROOT/results/testbed"
out="$out_dir/$CLUSTER_NAME.json"
mkdir -p "$out_dir"
server_version="$(kc version -o json 2>/dev/null | kp_py "$KP_JSON_PY" get - serverVersion.gitVersion "")" || server_version=""
server_version="$(printf '%s' "$server_version" | tr -d '\r')"
node_image_id="$(docker inspect -f '{{.Image}}' "$CLUSTER_NAME-control-plane" 2>/dev/null | tr -d '\r')" || node_image_id=""
docker_info="$(docker info --format '{{.ServerVersion}}|{{.OperatingSystem}}|{{.KernelVersion}}|{{.CgroupVersion}}|{{.CgroupDriver}}' 2>/dev/null | tr -d '\r')" || docker_info=""

args_file="$(mktemp "${TMPDIR:-/tmp}/kp-up.XXXXXX")"
trap 'rm -f "$args_file"' EXIT
{
  printf '%s\n' "format=kubepulse-testbed/v1" "profile=$PROFILE" "cluster=$CLUSTER_NAME" "context=$KCTX"
  printf '%s\n' "updated_at=$(utc_now)" "reused:=$reused" "kind_version=$KIND_VERSION" "kind_bin=$(kind_bin)"
  printf '%s\n' "required_kind_version=${REQUIRED_KIND_VERSION:-}" "node_image=$KIND_IMAGE" "node_image_pinned:=$image_pinned"
  printf '%s\n' "node_image_id=$node_image_id" "server_version=$server_version"
  printf '%s\n' "kind_config=${KIND_CONFIG#"$KP_ROOT"/}" "kind_config_sha256=$(kp_sha256 "$KIND_CONFIG")"
  printf '%s\n' "cni=$CNI"
  if [ "$CNI" = calico ]; then
    printf '%s\n' "cni_version=$CALICO_VERSION" "calico_installation=${CALICO_INSTALLATION#"$KP_ROOT"/}"
    printf '%s\n' "calico_installation_sha256=$(kp_sha256 "$CALICO_INSTALLATION")" "tigera_operator_manifest_sha256=$operator_manifest_sha"
    op_image="$(kc -n tigera-operator get deploy tigera-operator -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null)" || op_image=""
    printf '%s\n' "tigera_operator_image=$op_image"
  else
    printf '%s\n' "cni_version=kindnet (bundled with the node image)"
  fi
  if [ -n "$docker_info" ]; then
    IFS='|' read -r d_ver d_os d_kernel d_cg d_cgdrv <<EOF
$docker_info
EOF
    printf '%s\n' "docker.server_version=$d_ver" "docker.operating_system=$d_os" "docker.kernel=$d_kernel"
    printf '%s\n' "docker.cgroup_version=$d_cg" "docker.cgroup_driver=$d_cgdrv"
  fi
  kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.status.nodeInfo.kubeletVersion}{"|"}{.status.nodeInfo.containerRuntimeVersion}{"|"}{.status.nodeInfo.kernelVersion}{"\n"}{end}' 2>/dev/null |
    tr -d '\r' | while IFS='|' read -r n kv rt kern; do
    [ -n "$n" ] || continue
    printf '%s\n' "node_versions.$n=$kv" "node_runtimes.$n=$rt" "node_kernels.$n=$kern"
  done
} >"$args_file"

json="$(
  set --
  while IFS= read -r line; do
    [ -n "$line" ] && set -- "$@" "$line"
  done <"$args_file"
  kp_py "$KP_JSON_PY" object --pretty "$@"
)" || die "cannot encode $out"
printf '%s\n' "$json" >"$out.tmp"
mv -f "$out.tmp" "$out"
log "cluster $CLUSTER_NAME ready (context $KCTX, server $server_version); wrote ${out#"$KP_ROOT"/}"
