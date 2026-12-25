# shellcheck shell=bash
# testbed/vm/lib-vm.sh: helpers for the Tier 2 recipe (kubeadm on VMs, upgrade-replay skill).
# UNTESTED against real VMs. Sourced by the scripts in testbed/vm/ and by the Tier 2 scenarios.
#
# Providers (T2_PROVIDER in vm.env): multipass (the default; local VMs, implemented below) and
# azure (billable cloud VMs, testbed/vm/lib-azure.sh). Callers use only these provider-neutral
# helpers, which check the VM name (kubepulse-t2-*) and then dispatch to <provider>_vm_*:
#
#   vm_launch VM ROLE       create VM (ROLE: cp or worker)
#   vm_exists VM            0 when VM exists
#   vm_sh VM SCRIPT...      run SCRIPT as root inside VM (the words are joined with spaces)
#   vm_prep VM ARGS...      run node-prep.sh (copied in by create.sh) as root, with the pins
#   vm_copy SRC VM DEST     copy the host file SRC to DEST inside VM
#   vm_ip VM                VM's private IPv4 address (what kubeadm uses)
#   vm_public_ip VM         VM's IPv4 address as seen from this host (Azure: its public IP)
#   vm_delete VM            delete VM
#   vm_wait_ssh VM [S]      wait up to S seconds (default 600) until vm_sh works
#
# and, per cluster: t2_require_provider_tools, t2_check_provider_config (static checks; creates
# nothing), t2_write_teardown [DIR] (writes and prints the teardown command; always before any
# create), t2_provider_prepare (Azure: resource group, budget, network), t2_cluster_exists,
# t2_provider_down, t2_teardown_cmd.
#
# Scenarios: t2_use_scenario DIR makes load_vm_env source DIR/scenario.env before vm.env, so a
# Tier 2 scenario's K8S_FROM, K8S_TO, T2_NAME, T2_WORKERS and CALICO_VERSION win over the defaults.
# DIR/lib-t2.sh may define the hooks t2_precondition (cluster-init.sh) and t2_evidence LABEL
# (upgrade.sh, after every step).
#
# Safety: the VM cluster's kubectl context is kubepulse-t2-<T2_NAME>. The default sandbox
# patterns (kind-kubepulse-*) do not match it, so every script that changes the cluster
# refuses to run until the USER allows it, by adding `kubepulse-t2-*` to
# .claude/sandbox-contexts or exporting KUBEPULSE_SANDBOX_CONTEXTS='kubepulse-t2-*'.
# Agents never edit .claude/sandbox-contexts.

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/lib.sh"
VM_DIR="$KP_ROOT/testbed/vm"
# shellcheck disable=SC2034 # used by create.sh, which sources this file
VM_DIR_POSIX="$KP_ROOT_POSIX/testbed/vm"
T2_PINS_FILE="$VM_DIR/k8s-binaries.sha256"

# kp_posix_path PATH: the POSIX form of PATH (/c/Users/... on Windows). ssh, scp and ssh-keygen are
# MSYS programs in Git Bash, and scp reads "C:/x" as host "C".
kp_posix_path() {
  case "$1" in
    [A-Za-z]:*)
      if command -v cygpath >/dev/null 2>&1; then
        cygpath -u -- "$1"
        return 0
      fi
      ;;
  esac
  printf '%s\n' "$1"
}

# kp_shq WORD: WORD quoted for a POSIX shell (single quotes).
kp_shq() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# kp_redact_ids: stdin to stdout with GUIDs (subscription and tenant ids), e-mail addresses and
# /subscriptions/<id> paths replaced. Used on Azure CLI error text before it is shown.
kp_redact_ids() {
  sed -E \
    -e 's/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/<id>/g' \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/<email>/g' \
    -e 's#/subscriptions/[^/ "]+#/subscriptions/<id>#g' \
    -e 's#/tenants/[^/ "]+#/tenants/<id>#g'
}

# t2_use_scenario DIR: load DIR/scenario.env in load_vm_env (exported, so child scripts follow).
t2_use_scenario() {
  local dir="${1:-}"
  [ -n "$dir" ] || die "t2_use_scenario: no directory"
  [ -d "$dir" ] || [ -d "$KP_ROOT/$dir" ] || die "no such scenario directory: $dir"
  [ -d "$dir" ] || dir="$KP_ROOT/$dir"
  dir="$(kp_abspath "$dir")" || die "cannot resolve $dir"
  [ -f "$dir/scenario.env" ] || die "$dir has no scenario.env"
  T2_SCENARIO_DIR="$dir"
  export T2_SCENARIO_DIR
}

# load_vm_env: read the scenario's scenario.env (t2_use_scenario), then vm.env, and derive the VM
# names, the context, the kubeconfig path and the provider's settings.
load_vm_env() {
  local i
  if [ -n "${T2_SCENARIO_DIR:-}" ]; then
    [ -f "$T2_SCENARIO_DIR/scenario.env" ] || die "T2_SCENARIO_DIR=$T2_SCENARIO_DIR has no scenario.env"
    # shellcheck source=/dev/null
    . "$T2_SCENARIO_DIR/scenario.env"
  fi
  # shellcheck source=testbed/vm/vm.env
  . "$VM_DIR/vm.env"
  case "$T2_PROVIDER" in
    multipass | azure) ;;
    *) die "unknown T2_PROVIDER '$T2_PROVIDER' (multipass or azure)" ;;
  esac
  case "$T2_NAME" in
    '' | -* | *- | *[!a-z0-9-]*) die "invalid T2_NAME '$T2_NAME' (lowercase letters, digits, '-')" ;;
  esac
  [ "${#T2_NAME}" -le 24 ] || die "T2_NAME '$T2_NAME' is longer than 24 characters"
  case "$T2_WORKERS" in '' | *[!0-9]*) die "T2_WORKERS must be a number" ;; esac
  [ "$T2_WORKERS" -ge 1 ] && [ "$T2_WORKERS" -le 5 ] || die "T2_WORKERS must be 1 to 5"
  t2_check_version "$K8S_FROM" K8S_FROM
  t2_check_version "$K8S_TO" K8S_TO
  T2_PREFIX="kubepulse-t2-$T2_NAME"
  VM_CP="$T2_PREFIX-cp"
  VM_WORKERS=""
  i=1
  while [ "$i" -le "$T2_WORKERS" ]; do
    VM_WORKERS="$VM_WORKERS${VM_WORKERS:+ }$T2_PREFIX-w$i"
    i=$((i + 1))
  done
  T2_CONTEXT="$T2_PREFIX"
  KCTX="$T2_CONTEXT"
  T2_CACHE="$KP_ROOT/.cache/vm/$T2_PREFIX"
  T2_CACHE_POSIX="$KP_ROOT_POSIX/.cache/vm/$T2_PREFIX"
  T2_KUBECONFIG="$T2_CACHE/kubeconfig"
  # shellcheck disable=SC2034 # used by cluster-init.sh and upgrade.sh, which source this file
  S1_DIR="$KP_ROOT/scenarios/S1-reddit-rr"
  case "$T2_PROVIDER" in
    multipass) VM_HOME=/home/ubuntu ;;
    azure)
      if [ -z "${KP_AZURE_LOADED:-}" ]; then
        # shellcheck source=testbed/vm/lib-azure.sh
        . "$VM_DIR/lib-azure.sh"
      fi
      azure_load_env
      VM_HOME="/home/$T2_AZURE_ADMIN"
      ;;
  esac
  export KCTX
}

# t2_check_version VERSION NAME: VERSION must look like v1.NN.P.
t2_check_version() {
  case "$1" in
    v1.[0-9]*.[0-9]*) ;;
    *) die "$2 must look like v1.NN.P, got '$1'" ;;
  esac
  case "${1#v1.}" in
    *[!0-9.]* | *.*.*) die "$2 must look like v1.NN.P, got '$1'" ;;
  esac
}

# t2_minor VERSION: v1.34.13 -> 1.34
t2_minor() {
  local rest="${1#v}"
  printf '%s.%s\n' "${rest%%.*}" "$(printf '%s' "${rest#*.}" | cut -d. -f1)"
}

vm_all() { printf '%s %s\n' "$VM_CP" "$VM_WORKERS"; }

require_vm_name() {
  case "${1:-}" in
    kubepulse-t2-*) ;;
    *) die "refusing VM name '${1:-}': Tier 2 VMs are named kubepulse-t2-*" ;;
  esac
  case "$1" in
    *[!a-z0-9-]*) die "refusing VM name '$1': lowercase letters, digits and '-' only" ;;
  esac
}

# ------------------------------------------------------------------ provider dispatch
vm_launch() {
  require_vm_name "$1"
  case "${2:-}" in cp | worker) ;; *) die "vm_launch $1: ROLE must be cp or worker" ;; esac
  "${T2_PROVIDER}_vm_launch" "$1" "$2"
}
vm_exists() {
  require_vm_name "$1"
  "${T2_PROVIDER}_vm_exists" "$1"
}
vm_sh() {
  local vm="$1"
  shift
  require_vm_name "$vm"
  "${T2_PROVIDER}_vm_sh" "$vm" "$*"
}
vm_copy() { # src vm dest
  [ -f "$1" ] || die "vm_copy: no such file $1"
  require_vm_name "$2"
  "${T2_PROVIDER}_vm_copy" "$1" "$2" "$3"
}
vm_ip() {
  require_vm_name "$1"
  "${T2_PROVIDER}_vm_ip" "$1"
}
vm_public_ip() {
  require_vm_name "$1"
  "${T2_PROVIDER}_vm_public_ip" "$1"
}
vm_delete() {
  require_vm_name "$1"
  "${T2_PROVIDER}_vm_delete" "$1"
}
vm_wait_ssh() { # vm [timeout_s]
  require_vm_name "$1"
  wait_until "${2:-600}" 10 "${T2_PROVIDER}_vm_ssh_ok" "$1"
}
t2_require_provider_tools() { "${T2_PROVIDER}_require_tools"; }
t2_check_provider_config() { "${T2_PROVIDER}_check_config"; }
t2_provider_prepare() { "${T2_PROVIDER}_provider_prepare"; }
t2_cluster_exists() { "${T2_PROVIDER}_cluster_exists"; }
t2_provider_down() { "${T2_PROVIDER}_provider_down"; }
t2_teardown_cmd() { "${T2_PROVIDER}_teardown_cmd"; }

# vm_launch_if_missing VM ROLE
vm_launch_if_missing() {
  if vm_exists "$1"; then
    log "$1 exists; reusing it"
  else
    log "launching $1 ($2)"
    vm_launch "$1" "$2"
  fi
}

# t2_write_teardown [RUN_DIR]: write the exact teardown command to RUN_DIR/teardown.txt (default
# results/tier2/_vm/<prefix>/) and print it. Runs before anything is created; the Azure create
# helpers refuse to run until this file exists (T2_TEARDOWN_FILE).
t2_write_teardown() {
  local dir="${1:-}" cmd scripted
  [ -n "$dir" ] || dir="$KP_ROOT/results/tier2/_vm/$T2_PREFIX"
  mkdir -p "$dir" || die "cannot create $dir"
  cmd="$(t2_teardown_cmd)"
  scripted="T2_PROVIDER=$T2_PROVIDER T2_NAME=$T2_NAME bash testbed/vm/down.sh"
  {
    printf '# Teardown for %s (%s), written %s before anything was created.\n' "$T2_PREFIX" "$T2_PROVIDER" "$(utc_now)"
    printf '%s\n' "$cmd"
    printf '# or, scripted (waits for the deletion and confirms it):\n'
    printf '%s\n' "$scripted"
  } >"$dir/teardown.txt.tmp" || die "cannot write $dir/teardown.txt"
  mv -f "$dir/teardown.txt.tmp" "$dir/teardown.txt"
  T2_TEARDOWN_FILE="$dir/teardown.txt"
  export T2_TEARDOWN_FILE
  log "TEARDOWN (written to ${T2_TEARDOWN_FILE#"$KP_ROOT"/}): $cmd"
  log "  or: $scripted"
}

# ------------------------------------------------------------------ node preparation and pins
# t2_binary_pin NAME VERSION: the pinned sha256 of NAME-VERSION-linux-amd64 (k8s-binaries.sha256).
t2_binary_pin() {
  local want
  want="$(awk -v n="$1-$2-linux-amd64" '$2 == n {print $1; exit}' "$T2_PINS_FILE" 2>/dev/null)" || want=""
  [ "${#want}" -eq 64 ] || return 1
  printf '%s\n' "$want"
}

# vm_prep VM SUBCOMMAND ARGS...: run node-prep.sh (copied in by create.sh) as root with the pins.
# For `binaries VERSION NAME...` the pinned sha256 of each binary is passed as PIN_<NAME>.
vm_prep() {
  local vm="$1" cmd a name pin version
  shift
  require_vm_name "$vm"
  cmd="env CRICTL_VERSION=$(kp_shq "$CRICTL_VERSION") CRICTL_SHA256_AMD64=$(kp_shq "$CRICTL_SHA256_AMD64")"
  cmd="$cmd CNI_PLUGINS_VERSION=$(kp_shq "$CNI_PLUGINS_VERSION") CNI_PLUGINS_SHA256_AMD64=$(kp_shq "$CNI_PLUGINS_SHA256_AMD64")"
  cmd="$cmd K8S_RELEASE_TEMPLATES=$(kp_shq "$K8S_RELEASE_TEMPLATES") KUBELET_SERVICE_SHA256=$(kp_shq "$KUBELET_SERVICE_SHA256")"
  cmd="$cmd KUBEADM_DROPIN_SHA256=$(kp_shq "$KUBEADM_DROPIN_SHA256")"
  if [ "${1:-}" = binaries ]; then
    version="${2:-}"
    t2_check_version "$version" "binaries VERSION"
    for name in "${@:3}"; do
      case "$name" in kubeadm | kubelet | kubectl) ;; *) die "vm_prep: unknown binary $name" ;; esac
      pin="$(t2_binary_pin "$name" "$version")" ||
        die "no pinned sha256 for $name $version in testbed/vm/k8s-binaries.sha256. Add '<sha256>  $name-$version-linux-amd64' from https://dl.k8s.io/release/$version/bin/linux/amd64/$name.sha256 first."
      cmd="$cmd PIN_$(printf '%s' "$name" | tr '[:lower:]' '[:upper:]')=$pin"
    done
  fi
  cmd="$cmd bash $(kp_shq "$VM_HOME/node-prep.sh")"
  for a in "$@"; do cmd="$cmd $(kp_shq "$a")"; done
  vm_sh "$vm" "$cmd"
}

# ------------------------------------------------------------------ cluster helpers
# t2_kubeadm_init_cmd CP_PRIVATE_IP [CP_PUBLIC_IP]: the kubeadm init command. With a public IP
# (Azure) the API server certificate also names it, so the private kubeconfig can use it.
t2_kubeadm_init_cmd() {
  local cmd
  cmd="kubeadm init --kubernetes-version $K8S_FROM --pod-network-cidr $T2_POD_CIDR --apiserver-advertise-address $1 --node-name $VM_CP --cri-socket unix:///run/containerd/containerd.sock"
  if [ -n "${2:-}" ]; then cmd="$cmd --apiserver-cert-extra-sans $2"; fi
  printf '%s\n' "$cmd"
}

# t2_calico_installation: the Installation file for this provider (T2_CALICO_INSTALLATION wins).
t2_calico_installation() {
  local f="${T2_CALICO_INSTALLATION:-}"
  if [ -z "$f" ]; then
    case "$T2_PROVIDER" in
      azure) f="testbed/assets/calico/installation-vxlan.yaml" ;;
      *) f="testbed/assets/calico/installation-bgp-ipip.yaml" ;;
    esac
  fi
  case "$f" in /* | [A-Za-z]:*) ;; *) f="$KP_ROOT/$f" ;; esac
  [ -f "$f" ] || die "Calico Installation file not found: $f"
  printf '%s\n' "$f"
}

# t2_cni_mode: vxlan or bgp-ipip, from the encapsulation of the Installation in use.
t2_cni_mode() {
  local f enc
  f="$(t2_calico_installation)" || return 1
  enc="$(awk '$1 == "encapsulation:" {print $2; exit}' "$f")"
  case "$enc" in
    VXLAN | VXLANCrossSubnet) printf 'vxlan\n' ;;
    IPIP | IPIPCrossSubnet) printf 'bgp-ipip\n' ;;
    *) printf '%s\n' "${enc:-unknown}" ;;
  esac
}

# t2_manifest_args: KEY=VALUE lines describing the Tier 2 testbed, for write_manifest.
t2_manifest_args() {
  printf '%s\n' "tier:=2" "provider=$T2_PROVIDER" "profile=tier2-$T2_PROVIDER" "cluster=$T2_PREFIX" \
    "context=$T2_CONTEXT" "kind_version:=null" "cni=calico" "cni_version=calico $CALICO_VERSION" \
    "cni_mode=$(t2_cni_mode)" "versions.from=$K8S_FROM" "versions.to=$K8S_TO" "pod_cidr=$T2_POD_CIDR" \
    "nodes.control_plane:=1" "nodes.workers:=$T2_WORKERS" "teardown_command=$(t2_teardown_cmd)" \
    "kubeadm_upgrade_node_args=${T2_KUBEADM_UPGRADE_NODE_ARGS:-}"
  "${T2_PROVIDER}_manifest_args"
}

# t2_kc ARGS...: kubectl against the VM cluster through its private kubeconfig. Refuses to
# run until require_sandbox_context has accepted $T2_CONTEXT.
t2_kc() {
  [ "${_KP_SANDBOX_OK:-}" = "$T2_CONTEXT" ] || die "t2_kc: call require_sandbox_context \"\$T2_CONTEXT\" first"
  [ -s "$T2_KUBECONFIG" ] || die "t2_kc: no kubeconfig at $T2_KUBECONFIG (run cluster-init.sh)"
  kubectl --kubeconfig "$T2_KUBECONFIG" --context "$T2_CONTEXT" "$@"
}

# t2_calicoctl ARGS...: calicoctl (Kubernetes datastore) against the VM cluster.
t2_calicoctl() {
  [ "${_KP_SANDBOX_OK:-}" = "$T2_CONTEXT" ] || die "t2_calicoctl: call require_sandbox_context first"
  [ -n "${KP_CALICOCTL:-}" ] || ensure_calicoctl "$CALICO_VERSION"
  DATASTORE_TYPE=kubernetes KUBECONFIG="$T2_KUBECONFIG" "$KP_CALICOCTL" "$@"
}

# t2_bird_routes VM: number of BIRD routes in the VM's main table.
t2_bird_routes() { vm_sh "$1" 'ip route show proto bird 2>/dev/null' 2>/dev/null | tr -d '\r' | grep -c . || true; }

# t2_node_ready NODE: the status of NODE's Ready condition (True, False, Unknown) or "" on error.
t2_node_ready() {
  t2_kc get node "$1" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null | tr -d '\r'
}

# t2_verify_node_ready NODE [KEY=VALUE...]: the verify.sh probe of S9 and S13. Prints one JSON line
# (metric node_ready: 1 when NODE's Ready condition is True, else 0) and returns 0 healthy,
# 10 impacted (Ready is False or Unknown), 2 probe error (the API server did not answer). Vantage
# point: the API server for Ready, and SSH for the kubelet's systemd state (evidence only), so the
# probe keeps working while NODE's kubelet is down.
t2_verify_node_ready() {
  local node="$1" ready active kver
  shift
  ready="$(t2_node_ready "$node")"
  if [ -z "$ready" ]; then
    kp_py "$KP_JSON_PY" object --ts "metric=node_ready" "value:=null" "state=error" "node=$node" \
      "error=the API server did not return the node's Ready condition" "$@"
    return 2
  fi
  active="$(vm_sh "$node" 'systemctl is-active kubelet || true' 2>/dev/null | tr -d '\r' | head -n 1)" || active=""
  kver="$(t2_kc get node "$node" -o jsonpath='{.status.nodeInfo.kubeletVersion}' 2>/dev/null | tr -d '\r')" || kver=""
  if [ "$ready" = True ]; then
    kp_py "$KP_JSON_PY" object --ts "metric=node_ready" "value:=1" "state=healthy" "node=$node" "ready=$ready" \
      "kubelet_active=${active:-unknown}" "node_kubelet_version=$kver" "$@"
    return 0
  fi
  kp_py "$KP_JSON_PY" object --ts "metric=node_ready" "value:=0" "state=impacted" "node=$node" "ready=$ready" \
    "kubelet_active=${active:-unknown}" "node_kubelet_version=$kver" "$@"
  return 10
}

# t2_kubelet_failure_evidence NODE DIR PATTERN: the kubelet's systemd state, the last 200 journal
# lines and the first line matching PATTERN (extended regex, case-insensitive) into DIR.
t2_kubelet_failure_evidence() {
  local node="$1" dir="$2" pattern="$3" line found=false
  mkdir -p "$dir"
  vm_sh "$node" 'systemctl show kubelet -p ActiveState -p SubState -p NRestarts -p ExecMainStatus -p ExecMainCode 2>&1 || true' \
    >"$dir/kubelet-systemd.txt" 2>&1 || true
  vm_sh "$node" 'journalctl -u kubelet --no-pager -o short-iso -n 200 2>&1 || true' >"$dir/kubelet-journal.txt" 2>&1 || true
  vm_sh "$node" '/usr/local/bin/kubelet --version 2>&1 || true' >"$dir/kubelet-binary-version.txt" 2>&1 || true
  line="$(tr -d '\r' <"$dir/kubelet-journal.txt" | grep -iE -m 1 -- "$pattern" || true)"
  [ -z "$line" ] || found=true
  kp_py "$KP_JSON_PY" object --pretty --ts "node=$node" "pattern=$pattern" "found:=$found" "line=$line" \
    "systemd=$(tr -d '\r' <"$dir/kubelet-systemd.txt" | tr '\n' ' ')" >"$dir/kubelet-failure.json"
}

# t2_snapshot DIR NODEFACTS_OUT: node facts over SSH, then testbed/snapshot.py with them.
t2_snapshot() {
  local out="$1" facts="$2"
  mkdir -p "$(dirname "$facts")"
  if ! bash "$VM_DIR/nodefacts.sh" --out "$facts"; then
    warn "node facts over SSH failed; the snapshot has no nodefacts.jsonl"
    facts=""
  fi
  if [ -n "$facts" ]; then
    KUBECONFIG="$T2_KUBECONFIG" kp_py "$KP_ROOT/testbed/snapshot.py" --context "$T2_CONTEXT" --out "$out" \
      --nodefacts-file "$facts"
  else
    KUBECONFIG="$T2_KUBECONFIG" kp_py "$KP_ROOT/testbed/snapshot.py" --context "$T2_CONTEXT" --out "$out"
  fi
}

# ------------------------------------------------------------------ provider: multipass
multipass_require_tools() { require_cmd multipass; }
multipass_check_config() { :; }
multipass_provider_prepare() { :; }
multipass_vm_exists() { multipass info "$1" >/dev/null 2>&1; }
multipass_vm_launch() { # vm role
  local cpus mem
  if [ "$2" = cp ]; then
    cpus="$T2_CP_CPUS"
    mem="$T2_CP_MEM"
  else
    cpus="$T2_WORKER_CPUS"
    mem="$T2_WORKER_MEM"
  fi
  multipass launch "$T2_UBUNTU" --name "$1" --cpus "$cpus" --memory "$mem" --disk "$T2_DISK"
}
multipass_vm_sh() { multipass exec "$1" -- sudo bash -c "$2"; }
multipass_vm_ssh_ok() { multipass exec "$1" -- true >/dev/null 2>&1; }
multipass_vm_copy() { multipass transfer "$(kp_native_path "$1")" "$2:$3"; }
multipass_vm_ip() { multipass exec "$1" -- hostname -I | tr -d '\r' | awk '{print $1}'; }
multipass_vm_public_ip() { multipass_vm_ip "$1"; }
multipass_vm_delete() { multipass delete --purge "$1"; }
multipass_cluster_exists() {
  local vm
  for vm in $(vm_all); do
    if multipass_vm_exists "$vm"; then return 0; fi
  done
  return 1
}
multipass_teardown_cmd() { printf 'multipass delete --purge %s\n' "$(vm_all)"; }
multipass_manifest_args() {
  printf '%s\n' "node_image=ubuntu:$T2_UBUNTU (multipass)" \
    "tool_versions.multipass=$(multipass version 2>/dev/null | tr -d '\r' | head -n 1)"
}
multipass_provider_down() {
  local vm existing=""
  for vm in $(vm_all); do
    require_vm_name "$vm"
    if multipass_vm_exists "$vm"; then existing="$existing $vm"; fi
  done
  if [ -n "$existing" ]; then
    log "deleting VMs:$existing"
    # shellcheck disable=SC2086 # one argument per VM name
    multipass delete --purge $existing
  else
    log "no VMs named $T2_PREFIX-*"
  fi
}
