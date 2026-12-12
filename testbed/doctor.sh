#!/usr/bin/env bash
# testbed/doctor.sh: check prerequisites for the testbed (kind-testbed skill). Read-only:
# it never creates clusters or changes system settings; it prints the commands to run.
# Exit 1 when a hard requirement is missing; warnings do not fail.
#
# Docker Desktop (Windows, macOS): kind nodes run in Docker's Linux VM, so the cgroup
# mode, inotify limits and memory that matter are the VM's, not the host's. cgroup and
# memory come from `docker info`. `docker info` does not report inotify limits, so they
# are read from a running kubepulse-* kind node container when one exists (docker exec,
# read-only) and otherwise skipped with the command to check them later.
set -uo pipefail

# shellcheck source=testbed/lib.sh
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"

fails=0
warns=0
ok() { printf '  [ok]   %s\n' "$*"; }
bad() {
  printf '  [FAIL] %s\n' "$*"
  fails=$((fails + 1))
}
wrn() {
  printf '  [warn] %s\n' "$*"
  warns=$((warns + 1))
}
skip() { printf '  [skip] %s\n' "$*"; }
info() { printf '  [info] %s\n' "$*"; }
hint() { printf '         %s\n' "$*"; }
section() { printf '\n%s\n' "$*"; }

GIB=1073741824
MIN_MEM_BYTES=$((6 * GIB))
MIN_WATCHES=524288
MIN_INSTANCES=512

first_line() { "$@" 2>/dev/null | tr -d '\r' | grep -v '^[[:space:]]*$' | head -n 1; }
gib() { awk -v b="$1" 'BEGIN { printf "%.1f GiB", b / 1073741824 }'; }

# ------------------------------------------------------------------ platform
section "Platform"
info "host: $(uname -srm 2>/dev/null) ($KP_OS/$KP_ARCH), bash $BASH_VERSION"
info "repository: $KP_ROOT"
case "$KP_ROOT" in
  *' '*) info "the repository path contains spaces; testbed scripts quote paths, but third-party tools may not" ;;
esac

# ------------------------------------------------------------------ tools
section "Tools"
docker_up=false
if command -v docker >/dev/null 2>&1; then
  ok "docker CLI $(first_line docker version --format '{{.Client.Version}}')"
  if docker_daemon_up; then
    docker_up=true
    ok "docker daemon $(first_line docker version --format '{{.Server.Version}}') ($(first_line docker context show 2>/dev/null || echo default) context)"
  else
    bad "docker daemon not reachable"
    if [ "$KP_OS" = linux ]; then hint "sudo systemctl start docker (and add yourself to the docker group)"; else hint "start Docker Desktop and wait until it reports 'Engine running'"; fi
  fi
else
  bad "docker CLI not found"
  hint "install Docker Desktop (Windows, macOS) or Docker Engine (Linux)"
fi

if command -v kind >/dev/null 2>&1; then
  ok "kind $(first_line kind version) (profiles default and calico-rr need v0.25.0)"
else
  bad "kind not found"
  hint "https://kind.sigs.k8s.io/docs/user/quick-start/#installation (v0.25.0 for the default profiles)"
fi
legacy="$KP_ROOT/bin/kind-v0.20.0$KP_EXE"
if [ -x "$legacy" ]; then
  ok "bin/kind-v0.20.0$KP_EXE $(first_line "$legacy" version | awk '{print $2}') (profile calico-rr-v1-23)"
else
  wrn "bin/kind-v0.20.0$KP_EXE missing: profile calico-rr-v1-23 (Kubernetes 1.23) needs it"
  hint "make tools   (or KIND_BIN=/path/to/kind-v0.20.0)"
fi

if command -v kubectl >/dev/null 2>&1; then
  ok "kubectl $(first_line kubectl version --client | sed 's/^Client Version: //')"
else
  bad "kubectl not found"
fi

if [ -n "${KP_PY:-}" ]; then
  ok "python: $KP_PY ($(first_line "$KP_PY" --version))"
  for mod in yaml jsonschema; do
    if "$KP_PY" -c "import $mod" >/dev/null 2>&1; then
      ok "python module $mod"
    else
      bad "python module $mod missing"
      hint "$KP_PY -m pip install --user pyyaml jsonschema"
    fi
  done
else
  bad "no working Python 3.8+ (tried python3, python, py)"
  [ "$KP_OS" = windows ] && hint "on Windows, 'python3' is often the Microsoft Store stub; install Python from python.org or use 'py'"
fi

for t in curl git; do
  if command -v "$t" >/dev/null 2>&1; then
    ok "$(first_line "$t" --version | awk '{ if ($2 == "version") print $1, $3; else print $1, $2; exit }')"
  else
    bad "$t not found"
  fi
done
if command -v helm >/dev/null 2>&1; then
  ok "helm $(first_line helm version --short)"
else
  wrn "helm not found (needed for 'make install'; 'make tools' installs it into bin/)"
fi
if command -v shellcheck >/dev/null 2>&1; then
  ok "shellcheck $(first_line shellcheck --version | sed -n 's/^version: //p')"
else
  info "shellcheck not found: 'make test-testbed' skips the shellcheck step"
fi
info "calicoctl is downloaded on demand into bin/ with a pinned checksum (testbed/assets/calico/checksums.sha256)"

# ------------------------------------------------------------------ docker engine
section "Container engine (where kind nodes run)"
desktop=false
mem_total=""
if [ "$docker_up" = true ]; then
  dinfo="$(first_line docker info --format '{{.OperatingSystem}}|{{.KernelVersion}}|{{.CgroupVersion}}|{{.CgroupDriver}}|{{.MemTotal}}|{{.NCPU}}|{{.Architecture}}')"
  IFS='|' read -r d_os d_kernel d_cg d_cgdrv mem_total d_cpus d_arch <<EOF
$dinfo
EOF
  info "engine OS: ${d_os:-?}, kernel ${d_kernel:-?}, ${d_arch:-?}, ${d_cpus:-?} CPUs, $(gib "${mem_total:-0}")"
  case "${d_os:-}" in
    *"Docker Desktop"*) desktop=true ;;
  esac
  if [ "$KP_OS" != linux ]; then desktop=true; fi
  if [ "$desktop" = true ]; then
    info "Docker Desktop: kind nodes share the Docker VM's kernel; the checks below apply to that VM"
  fi
  if [ "$KP_ARCH" = arm64 ]; then
    info "arm64 host: kindest/node images used here are multi-arch, but old add-on images may be amd64-only (use Tier 2 then)"
  fi
else
  skip "engine details: the Docker daemon is not reachable"
fi

# ------------------------------------------------------------------ cgroups
section "cgroup mode"
if [ "$KP_OS" = linux ] && [ "$desktop" = false ]; then
  fs="$(stat -fc %T /sys/fs/cgroup 2>/dev/null)" || fs=""
  case "$fs" in
    cgroup2fs) ok "host cgroup v2 (unified)" ;;
    tmpfs) wrn "host cgroup v1: kind works, but Kubernetes 1.35+ needs cgroup v2 by default (S13 uses a Tier 2 VM instead)" ;;
    *) wrn "cannot determine the host cgroup mode (/sys/fs/cgroup is '${fs:-unknown}')" ;;
  esac
elif [ "$docker_up" = true ]; then
  case "${d_cg:-}" in
    2) ok "Docker VM uses cgroup v2 (driver ${d_cgdrv:-?}); the host's own cgroup mode does not apply" ;;
    1) wrn "Docker VM uses cgroup v1 (driver ${d_cgdrv:-?}): kind works, but Kubernetes 1.35+ needs cgroup v2" ;;
    *) wrn "docker info did not report a cgroup version" ;;
  esac
else
  skip "cgroup mode: on $KP_OS it is the Docker VM's, read from 'docker info', and the daemon is not reachable"
fi

# ------------------------------------------------------------------ inotify
section "inotify limits (fs.inotify.max_user_watches >= $MIN_WATCHES, max_user_instances >= $MIN_INSTANCES)"
check_inotify() { # source watches instances
  local src="$1" w="$2" i="$3" good=true
  case "$w$i" in '' | *[!0-9]*)
    wrn "could not read inotify limits from $src"
    return
    ;;
  esac
  if [ "$w" -lt "$MIN_WATCHES" ]; then good=false; fi
  if [ "$i" -lt "$MIN_INSTANCES" ]; then good=false; fi
  if [ "$good" = true ]; then
    ok "$src: max_user_watches=$w, max_user_instances=$i"
  else
    bad "$src: max_user_watches=$w, max_user_instances=$i (kubelet crash loops or 'too many open files' in kind nodes)"
    if [ "$desktop" = true ]; then
      hint "Docker Desktop VM (resets when Docker Desktop restarts; not verified on this machine, see testbed/NOTES.md):"
      hint "  docker run --rm --privileged --pid=host busybox:1.36.1 sysctl -w fs.inotify.max_user_watches=$MIN_WATCHES fs.inotify.max_user_instances=$MIN_INSTANCES"
    else
      hint "sudo sysctl -w fs.inotify.max_user_watches=$MIN_WATCHES fs.inotify.max_user_instances=$MIN_INSTANCES"
      hint "persist: printf 'fs.inotify.max_user_watches=$MIN_WATCHES\\nfs.inotify.max_user_instances=$MIN_INSTANCES\\n' | sudo tee /etc/sysctl.d/99-kind.conf"
    fi
  fi
}
if [ "$KP_OS" = linux ] && [ "$desktop" = false ]; then
  check_inotify "host" "$(cat /proc/sys/fs/inotify/max_user_watches 2>/dev/null)" "$(cat /proc/sys/fs/inotify/max_user_instances 2>/dev/null)"
elif [ "$docker_up" = true ]; then
  node="$(docker ps --filter 'name=^kubepulse-' --filter 'label=io.x-k8s.kind.role' --format '{{.Names}}' 2>/dev/null | tr -d '\r' | head -n 1)"
  if [ -n "$node" ]; then
    check_inotify "Docker VM (via kind node $node)" \
      "$(docker exec "$node" cat /proc/sys/fs/inotify/max_user_watches 2>/dev/null | tr -d '\r')" \
      "$(docker exec "$node" cat /proc/sys/fs/inotify/max_user_instances 2>/dev/null | tr -d '\r')"
  else
    skip "inotify limits live in the Docker VM and 'docker info' does not report them; no kubepulse-* kind node is running to read them from"
    hint "after 'make testbed-up', rerun 'make doctor', or check: docker exec <cluster>-control-plane cat /proc/sys/fs/inotify/max_user_watches"
  fi
else
  skip "inotify limits: on $KP_OS they are the Docker VM's, and the daemon is not reachable"
fi

# ------------------------------------------------------------------ memory
section "Memory (at least 6 GiB free for one Calico cluster; run one Calico cluster at a time)"
host_avail=""
if [ -n "${KP_PY:-}" ]; then
  host_avail="$(kp_py "$KP_JSON_PY" host-memory | kp_py "$KP_JSON_PY" get - available_bytes "" | tr -d '\r')"
  case "$host_avail" in '' | null | *[!0-9]*) host_avail="" ;; esac
fi
if [ "$KP_OS" = linux ] && [ "$desktop" = false ]; then
  if [ -z "$host_avail" ]; then
    wrn "cannot read available memory"
  elif [ "$host_avail" -ge "$MIN_MEM_BYTES" ]; then
    ok "host memory available: $(gib "$host_avail")"
  else
    bad "host memory available: $(gib "$host_avail") (< 6 GiB)"
  fi
else
  if [ "$docker_up" = true ] && [ -n "$mem_total" ]; then
    if [ "$mem_total" -ge "$MIN_MEM_BYTES" ]; then
      ok "Docker VM memory: $(gib "$mem_total")"
    else
      bad "Docker VM memory: $(gib "$mem_total") (< 6 GiB)"
      if [ "$KP_OS" = windows ]; then hint "WSL 2 backend: set 'memory=8GB' under [wsl2] in %UserProfile%\\.wslconfig, then 'wsl --shutdown'"; else hint "Docker Desktop > Settings > Resources > Memory"; fi
    fi
  else
    skip "Docker VM memory: the daemon is not reachable"
  fi
  if [ -z "$host_avail" ]; then
    wrn "cannot read the host's available memory"
  elif [ "$host_avail" -ge "$MIN_MEM_BYTES" ]; then
    ok "host memory available: $(gib "$host_avail")"
  else
    wrn "host memory available: $(gib "$host_avail") (< 6 GiB); the Docker VM may be starved"
  fi
fi

# ------------------------------------------------------------------ repository
section "Repository"
crlf=""
for f in "$KP_ROOT"/testbed/*.sh "$KP_ROOT"/testbed/profiles/*.env "$KP_ROOT"/scenarios/*.sh "$KP_ROOT"/scenarios/*/*.sh "$KP_ROOT"/scenarios/*/scenario.env; do
  [ -f "$f" ] || continue
  if grep -q "$(printf '\r')" "$f" 2>/dev/null; then crlf="$crlf ${f#"$KP_ROOT"/}"; fi
done
if [ -n "$crlf" ]; then
  bad "CRLF line endings in:$crlf"
  hint "git config core.autocrlf false, then: git rm --cached -r . && git reset --hard   (.gitattributes forces LF)"
else
  ok "testbed and scenario scripts use LF line endings"
fi
info "sandbox context patterns: $(sandbox_patterns | tr '\n' ' ')"
cur="$(first_line kubectl config current-context)"
if [ -n "$cur" ]; then
  if is_sandbox_context "$cur"; then
    info "current kubectl context: $cur (sandbox)"
  else
    info "current kubectl context: $cur (not a sandbox; testbed scripts always pass --context, so this is fine)"
  fi
fi
if [ -f "$KP_ROOT/testbed/snapshot.py" ]; then ok "testbed/snapshot.py present"; else wrn "testbed/snapshot.py missing (runs record snapshot failures)"; fi

printf '\n%d failure(s), %d warning(s)\n' "$fails" "$warns"
[ "$fails" -eq 0 ]
