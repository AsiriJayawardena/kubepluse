# shellcheck shell=bash
# testbed/lib.sh: helpers sourced by testbed, scenario and install scripts.
#
# Contract: .claude/skills/kind-testbed/SKILL.md (helper table). Sandbox rules:
# AGENTS.md "Cluster safety" and docs/specs/cluster-guard.md.
#
# Portability: bash 3.2 (macOS), Linux bash and Git Bash on Windows. No associative
# arrays, no mapfile/readarray, no ${var,,}. Callers choose their own `set` options;
# every helper works under `set -euo pipefail`.
#
# Windows (Git Bash) notes, details in testbed/NOTES.md:
# - KP_ROOT is a mixed path (C:/Users/...) so native programs (python, kubectl, kind,
#   docker, calicoctl) can open files below it. Bash handles both forms.
# - Automatic MSYS path conversion is switched off, so in-container paths such as
#   /var/run/calico/bird.ctl reach docker/kubectl exec unchanged. Convert host paths
#   from other sources with kp_native_path before giving them to native programs.
# - `python3` is often the Microsoft Store stub; kp_python probes python3, python, py.

if [ -n "${KP_LIB_LOADED:-}" ]; then
  return 0
fi
KP_LIB_LOADED=1

# ------------------------------------------------------------------ platform and paths
case "$(uname -s 2>/dev/null)" in
  MINGW* | MSYS* | CYGWIN*) KP_OS=windows ;;
  Darwin) KP_OS=darwin ;;
  Linux) KP_OS=linux ;;
  *) KP_OS=unknown ;;
esac
case "$(uname -m 2>/dev/null)" in
  x86_64 | amd64) KP_ARCH=amd64 ;;
  aarch64 | arm64) KP_ARCH=arm64 ;;
  *) KP_ARCH=unknown ;;
esac
KP_EXE=""
if [ "$KP_OS" = windows ]; then
  KP_EXE=".exe"
  export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'
fi

KP_ROOT_POSIX="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KP_ROOT="$KP_ROOT_POSIX"
if [ "$KP_OS" = windows ] && command -v cygpath >/dev/null 2>&1; then
  KP_ROOT="$(cygpath -m "$KP_ROOT_POSIX")"
fi
KP_JSON_PY="$KP_ROOT/testbed/kpjson.py"
case ":$PATH:" in
  *":$KP_ROOT_POSIX/bin:"*) ;;
  *) PATH="$KP_ROOT_POSIX/bin:$PATH" ;;
esac
export PATH

# kp_native_path PATH: a path native programs understand (C:/... on Windows).
kp_native_path() {
  if [ "$KP_OS" = windows ] && command -v cygpath >/dev/null 2>&1; then
    cygpath -m -- "$1"
  else
    printf '%s\n' "$1"
  fi
}

# kp_abspath PATH: absolute native path of an existing file or directory.
kp_abspath() {
  local p="$1" d b
  if [ -d "$p" ]; then
    d="$(cd "$p" && pwd)" || return 1
    kp_native_path "$d"
  else
    d="$(cd "$(dirname "$p")" && pwd)" || return 1
    b="$(basename "$p")"
    kp_native_path "$d/$b"
  fi
}

# ------------------------------------------------------------------ logging
log() { printf '[%s %s] %s\n' "${KP_LOG_TAG:-kubepulse}" "$(date -u +%H:%M:%S)" "$*" >&2; }
warn() { log "WARN: $*"; }
die() {
  log "ERROR: $*"
  exit 1
}

# require_cmd CMD [HINT]
require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "required command not found: $1${2:+ ($2)}"
}

# ------------------------------------------------------------------ python
# kp_python: print the first working Python 3.8+ interpreter (KP_PY, PYTHON, python3,
# python, py). Resolved once when lib.sh is sourced and exported as KP_PY.
kp_python() {
  if [ -n "${KP_PY:-}" ]; then
    printf '%s\n' "$KP_PY"
    return 0
  fi
  return 1
}

_kp_resolve_python() {
  local p
  if [ -n "${KP_PY:-}" ] && "$KP_PY" -c 'import sys' </dev/null >/dev/null 2>&1; then
    return 0
  fi
  KP_PY=""
  # shellcheck disable=SC2086 # PYTHON may name an interpreter with no spaces only
  for p in ${PYTHON:-} python3 python py; do
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' </dev/null >/dev/null 2>&1; then
      KP_PY="$p"
      break
    fi
  done
  export KP_PY
}
_kp_resolve_python

# kp_py ARGS...: run the resolved Python in isolated mode (-I).
kp_py() {
  [ -n "${KP_PY:-}" ] || die "no working Python 3.8+ found (tried \$PYTHON, python3, python, py)"
  "$KP_PY" -I "$@"
}

# utc_now: UTC timestamp with milliseconds, e.g. 2026-12-12T10:00:00.123Z
utc_now() { kp_py "$KP_JSON_PY" now; }

# kp_sha256 FILE: hex sha256 of a file.
kp_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    kp_py -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$(kp_native_path "$1")" | tr -d '\r'
  fi
}

# kp_curl ARGS...: curl with retries; Windows curl (Schannel) needs --ssl-no-revoke.
kp_curl() {
  if [ "$KP_OS" = windows ]; then
    curl -fsSL --retry 5 --retry-delay 5 --connect-timeout 30 --max-time 900 --ssl-no-revoke "$@"
  else
    curl -fsSL --retry 5 --retry-delay 5 --connect-timeout 30 --max-time 900 "$@"
  fi
}

# ------------------------------------------------------------------ sandbox contexts
# sandbox_patterns: one glob per line. Same semantics as the guard hook
# (.claude/hooks/guard_kube_context.py, load_sandbox_patterns): lines of
# .claude/sandbox-contexts with everything after '#' dropped and whitespace trimmed,
# then the comma-separated KUBEPULSE_SANDBOX_CONTEXTS; default kind-kubepulse-*.
sandbox_patterns() {
  local file="$KP_ROOT/.claude/sandbox-contexts" line rest item found=0
  if [ -f "$file" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line%%#*}"
      line="${line#"${line%%[![:space:]]*}"}"
      line="${line%"${line##*[![:space:]]}"}"
      if [ -n "$line" ]; then
        printf '%s\n' "$line"
        found=1
      fi
    done <"$file"
  fi
  rest="${KUBEPULSE_SANDBOX_CONTEXTS:-}"
  while [ -n "$rest" ]; do
    case "$rest" in
      *,*)
        item="${rest%%,*}"
        rest="${rest#*,}"
        ;;
      *)
        item="$rest"
        rest=""
        ;;
    esac
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    if [ -n "$item" ]; then
      printf '%s\n' "$item"
      found=1
    fi
  done
  if [ "$found" = 0 ]; then
    printf '%s\n' 'kind-kubepulse-*'
  fi
}

# is_sandbox_context CTX: 0 when CTX matches a sandbox pattern (case-sensitive glob,
# like Python's fnmatch.fnmatchcase).
is_sandbox_context() {
  local ctx="${1:-}" pat patterns
  [ -n "$ctx" ] || return 1
  patterns="$(sandbox_patterns)"
  while IFS= read -r pat; do
    [ -n "$pat" ] || continue
    # shellcheck disable=SC2254 # the pattern is a glob on purpose
    case "$ctx" in
      $pat) return 0 ;;
    esac
  done <<EOF
$patterns
EOF
  return 1
}

# require_sandbox_context [CTX]: refuse to continue unless CTX (default $KCTX, then the
# current kubectl context) is a sandbox. Every mutating script calls this first; kc
# refuses to run until it has passed for $KCTX.
require_sandbox_context() {
  local ctx="${1:-${KCTX:-}}"
  if [ -z "$ctx" ]; then
    ctx="$(kubectl config current-context 2>/dev/null | tr -d '\r')" || ctx=""
    [ -n "$ctx" ] || die "require_sandbox_context: no context given and no current kubectl context"
    log "no context given; checking the current kubectl context"
  fi
  if is_sandbox_context "$ctx"; then
    _KP_SANDBOX_OK="$ctx"
    log "target cluster context: $ctx (sandbox)"
    return 0
  fi
  die "context '$ctx' is not a sandbox context (allowed: $(sandbox_patterns | tr '\n' ' ')). Refusing to change it. Do not work around this check: ask the user, and only the user edits .claude/sandbox-contexts."
}

# ------------------------------------------------------------------ profiles and kubectl
# load_profile NAME: source testbed/profiles/NAME.env and set PROFILE, CLUSTER_NAME
# (default kubepulse-NAME), KCTX=kind-$CLUSTER_NAME, KIND_CONFIG (absolute), KIND_IMAGE,
# CNI, CALICO_VERSION, CALICO_INSTALLATION, REQUIRED_KIND_VERSION. Profiles are the only
# source of these values; stale values from the environment are discarded.
load_profile() {
  local name="${1:-}" file
  case "$name" in
    '' | -* | *[!a-z0-9-]*) die "invalid profile name '$name' (use lowercase letters, digits and '-')" ;;
  esac
  file="$KP_ROOT/testbed/profiles/$name.env"
  [ -f "$file" ] || die "unknown profile '$name' (no testbed/profiles/$name.env)"
  unset KIND_CONFIG KIND_IMAGE CNI CALICO_VERSION CALICO_INSTALLATION REQUIRED_KIND_VERSION CLUSTER_NAME
  # shellcheck source=/dev/null
  . "$file"
  CLUSTER_NAME="${CLUSTER_NAME:-kubepulse-$name}"
  # KP_CLUSTER_SUFFIX: a second cluster of the same profile next to the usual one. The remediation
  # harness sets it for each of its lanes (scenarios/remediate.sh), so its clusters never meet others.
  case "${KP_CLUSTER_SUFFIX:-}" in
    '') ;;
    *[!a-z0-9]* | ?????????*) die "invalid KP_CLUSTER_SUFFIX '$KP_CLUSTER_SUFFIX' (at most 8 lowercase letters and digits)" ;;
    *) CLUSTER_NAME="$CLUSTER_NAME-$KP_CLUSTER_SUFFIX" ;;
  esac
  case "$CLUSTER_NAME" in
    kubepulse-*) ;;
    *) die "refusing cluster name '$CLUSTER_NAME' from profile '$name': cluster names must start with kubepulse-" ;;
  esac
  case "$CLUSTER_NAME" in
    *[!a-z0-9-]* | *-) die "invalid cluster name '$CLUSTER_NAME' (lowercase letters, digits and '-')" ;;
  esac
  PROFILE="$name"
  KCTX="kind-$CLUSTER_NAME"
  CNI="${CNI:-default}"
  case "$CNI" in
    default | calico) ;;
    *) die "profile '$name': unsupported CNI '$CNI' (default or calico)" ;;
  esac
  [ -n "${KIND_IMAGE:-}" ] || die "profile '$name' does not set KIND_IMAGE"
  [ -n "${KIND_CONFIG:-}" ] || die "profile '$name' does not set KIND_CONFIG"
  case "$KIND_CONFIG" in
    /* | [A-Za-z]:*) ;;
    *) KIND_CONFIG="$KP_ROOT/$KIND_CONFIG" ;;
  esac
  if [ "$CNI" = calico ]; then
    [ -n "${CALICO_VERSION:-}" ] || die "profile '$name' uses Calico but does not set CALICO_VERSION"
    CALICO_INSTALLATION="${CALICO_INSTALLATION:-testbed/assets/calico/installation-bgp-ipip.yaml}"
    case "$CALICO_INSTALLATION" in
      /* | [A-Za-z]:*) ;;
      *) CALICO_INSTALLATION="$KP_ROOT/$CALICO_INSTALLATION" ;;
    esac
  fi
  export PROFILE CLUSTER_NAME KCTX KIND_CONFIG KIND_IMAGE CNI
  export CALICO_VERSION CALICO_INSTALLATION REQUIRED_KIND_VERSION
}

# kc ARGS...: kubectl pinned to the profile's context. Refuses to run until
# require_sandbox_context has accepted $KCTX in this shell.
kc() {
  [ -n "${KCTX:-}" ] || die "kc: KCTX is not set (call load_profile first)"
  [ "${_KP_SANDBOX_OK:-}" = "$KCTX" ] || die "kc: call require_sandbox_context before using kc ($KCTX not checked)"
  kubectl --context "$KCTX" "$@"
}

# ------------------------------------------------------------------ kind
# kind_bin: the kind binary to use. KIND_BIN wins (relative paths are tried against the
# working directory, then the repository root; '.exe' is added on Windows when needed).
# Otherwise bin/kind-$REQUIRED_KIND_VERSION when `make tools` installed it, else `kind`.
kind_bin() {
  local b="${KIND_BIN:-}"
  if [ -n "$b" ]; then
    case "$b" in
      /* | [A-Za-z]:*) ;;
      *)
        if [ ! -e "$b" ] && [ ! -e "$b$KP_EXE" ]; then
          b="$KP_ROOT/$b"
        fi
        ;;
    esac
    if [ ! -e "$b" ] && [ -n "$KP_EXE" ] && [ -e "$b$KP_EXE" ]; then
      b="$b$KP_EXE"
    fi
    if [ ! -e "$b" ]; then
      log "ERROR: KIND_BIN=$KIND_BIN not found"
      return 1
    fi
    printf '%s\n' "$b"
  elif [ -n "${REQUIRED_KIND_VERSION:-}" ] && [ -x "$KP_ROOT/bin/kind-$REQUIRED_KIND_VERSION$KP_EXE" ]; then
    printf '%s\n' "$KP_ROOT/bin/kind-$REQUIRED_KIND_VERSION$KP_EXE"
  else
    printf '%s\n' kind
  fi
}

# kind_cmd ARGS...: run the selected kind binary.
kind_cmd() {
  local b
  b="$(kind_bin)" || die "no usable kind binary"
  "$b" "$@"
}

# kind_version: e.g. v0.20.0
kind_version() { kind_cmd version 2>/dev/null | tr -d '\r' | awk '{print $2; exit}'; }

# check_kind_version: enforce REQUIRED_KIND_VERSION (node images are tied to the kind
# release that built them). Sets KIND_VERSION.
check_kind_version() {
  KIND_VERSION="$(kind_version)" || KIND_VERSION=""
  [ -n "$KIND_VERSION" ] || die "cannot run '$(kind_bin) version'; install kind or set KIND_BIN"
  if [ -n "${REQUIRED_KIND_VERSION:-}" ] && [ "$KIND_VERSION" != "$REQUIRED_KIND_VERSION" ]; then
    die "profile '${PROFILE:-?}' needs kind $REQUIRED_KIND_VERSION but $(kind_bin) is $KIND_VERSION. Run 'make tools' (installs bin/kind-$REQUIRED_KIND_VERSION), or set KIND_BIN to a $REQUIRED_KIND_VERSION binary."
  fi
  export KIND_VERSION
}

# kind_cluster_exists: 0 when the profile's kind cluster exists.
kind_cluster_exists() {
  [ -n "${CLUSTER_NAME:-}" ] || die "kind_cluster_exists: load_profile first"
  kind_cmd get clusters 2>/dev/null | tr -d '\r' | grep -qx -- "$CLUSTER_NAME"
}

# kind_nodes: the cluster's node container names, one per line, sorted.
kind_nodes() {
  [ -n "${CLUSTER_NAME:-}" ] || die "kind_nodes: load_profile first"
  kind_cmd get nodes --name "$CLUSTER_NAME" 2>/dev/null | tr -d '\r' | grep -v '^$' | sort
}

# cluster_kubeconfig [--refresh]: print the path of a private single-cluster kubeconfig
# (.cache/kind/<cluster>/kubeconfig, mode 600; directory mode 700). Written from
# `kind get kubeconfig`, never printed. up.sh refreshes it; down.sh removes it.
# shellcheck disable=SC2120 # --refresh is optional; most callers pass nothing
cluster_kubeconfig() {
  [ -n "${CLUSTER_NAME:-}" ] || die "cluster_kubeconfig: load_profile first"
  local dir="$KP_ROOT/.cache/kind/$CLUSTER_NAME" f
  f="$dir/kubeconfig"
  if [ ! -s "$f" ] || [ "${1:-}" = "--refresh" ]; then
    mkdir -p "$dir"
    chmod 700 "$dir" 2>/dev/null || true
    if ! (umask 077 && kind_cmd get kubeconfig --name "$CLUSTER_NAME" >"$f.tmp" 2>/dev/null) || [ ! -s "$f.tmp" ]; then
      rm -f "$f.tmp"
      die "cannot get the kubeconfig of kind cluster $CLUSTER_NAME (does it exist?)"
    fi
    chmod 600 "$f.tmp" 2>/dev/null || true
    mv -f "$f.tmp" "$f"
  fi
  printf '%s\n' "$f"
}

# docker_daemon_up: 0 when the docker CLI reaches a daemon.
docker_daemon_up() { docker version --format '{{.Server.Version}}' >/dev/null 2>&1; }

# ------------------------------------------------------------------ calicoctl
# ensure_calicoctl VERSION: install bin/calicoctl-VERSION from the Calico GitHub release
# and verify it against testbed/assets/calico/checksums.sha256 (lines
# "<sha256>  calicoctl-<version>-<os>-<arch>[.exe]"). Sets and exports KP_CALICOCTL.
# An unpinned binary is refused unless KP_ALLOW_UNPINNED=1, which records the hash it saw.
ensure_calicoctl() {
  local v="${1:-${CALICO_VERSION:-}}" asset dest want got sums
  [ -n "$v" ] || die "ensure_calicoctl: no version (pass one or load a Calico profile)"
  case "$v" in v[0-9]*) ;; *) die "ensure_calicoctl: bad version '$v'" ;; esac
  [ "$KP_OS" != unknown ] && [ "$KP_ARCH" != unknown ] || die "ensure_calicoctl: unsupported platform $(uname -sm)"
  asset="calicoctl-$KP_OS-$KP_ARCH$KP_EXE"
  dest="$KP_ROOT/bin/calicoctl-$v$KP_EXE"
  sums="$KP_ROOT/testbed/assets/calico/checksums.sha256"
  want=""
  if [ -f "$sums" ]; then
    want="$(awk -v n="calicoctl-$v-$KP_OS-$KP_ARCH$KP_EXE" '$2 == n {print $1; exit}' "$sums")"
  fi
  if [ -x "$dest" ]; then
    got="$(kp_sha256 "$dest")"
    if [ -z "$want" ] || [ "$got" = "$want" ]; then
      KP_CALICOCTL="$dest"
      export KP_CALICOCTL
      return 0
    fi
    warn "bin/calicoctl-$v$KP_EXE does not match its pinned checksum; downloading again"
  fi
  require_cmd curl
  mkdir -p "$KP_ROOT/bin"
  log "downloading calicoctl $v ($asset)"
  kp_curl -o "$dest.part" "https://github.com/projectcalico/calico/releases/download/$v/$asset" ||
    { rm -f "$dest.part"; die "calicoctl download failed"; }
  got="$(kp_sha256 "$dest.part")"
  if [ -n "$want" ]; then
    [ "$got" = "$want" ] || { rm -f "$dest.part"; die "calicoctl $v checksum mismatch: want $want, got $got"; }
    log "calicoctl checksum ok ($got)"
  elif [ "${KP_ALLOW_UNPINNED:-0}" = 1 ]; then
    warn "calicoctl $v ($asset) is not pinned; sha256 $got. Pin it: add '$got  calicoctl-$v-$KP_OS-$KP_ARCH$KP_EXE' to testbed/assets/calico/checksums.sha256"
  else
    rm -f "$dest.part"
    die "no pinned checksum for calicoctl-$v-$KP_OS-$KP_ARCH$KP_EXE in testbed/assets/calico/checksums.sha256 (downloaded sha256 $got). Verify it against the Calico release, add the line, or rerun with KP_ALLOW_UNPINNED=1."
  fi
  chmod 755 "$dest.part"
  mv -f "$dest.part" "$dest"
  KP_CALICOCTL="$dest"
  export KP_CALICOCTL
}

# calico_pin NAME: the pinned sha256 of NAME ("tigera-operator-v3.31.7.yaml") in
# testbed/assets/calico/checksums.sha256, or nothing.
calico_pin() {
  awk -v n="$1" '$2 == n {print $1; exit}' "$KP_ROOT/testbed/assets/calico/checksums.sha256" 2>/dev/null || true
}

# calico_release_manifest FILE VERSION: print the path of manifests/FILE (tigera-operator.yaml, or
# operator-crds.yaml from Calico 3.30 on) of Calico VERSION, downloaded once into
# .cache/calico/VERSION/ and verified against testbed/assets/calico/checksums.sha256
# ("<sha256>  <FILE without .yaml>-VERSION.yaml"). Unpinned manifests are refused unless
# KP_ALLOW_UNPINNED=1.
calico_release_manifest() {
  local name="${1:-}" v="${2:-}" dir f got want pin_name
  case "$name" in tigera-operator.yaml | operator-crds.yaml) ;; *) die "calico_release_manifest: unknown manifest '$name'" ;; esac
  case "$v" in v[0-9]*) ;; *) die "calico_release_manifest: bad version '$v'" ;; esac
  dir="$KP_ROOT/.cache/calico/$v"
  f="$dir/$name"
  pin_name="${name%.yaml}-$v.yaml"
  want="$(calico_pin "$pin_name")"
  if [ ! -s "$f" ]; then
    require_cmd curl
    mkdir -p "$dir"
    log "downloading $name for Calico $v"
    kp_curl -o "$f.part" "https://raw.githubusercontent.com/projectcalico/calico/$v/manifests/$name" ||
      { rm -f "$f.part"; die "download of $name ($v) failed"; }
    mv -f "$f.part" "$f"
  fi
  got="$(kp_sha256 "$f")"
  if [ -n "$want" ]; then
    [ "$got" = "$want" ] || { rm -f "$f"; die "$name ($v) checksum mismatch: want $want, got $got"; }
  elif [ "${KP_ALLOW_UNPINNED:-0}" = 1 ]; then
    warn "$name ($v) is not pinned (sha256 $got); add '$got  $pin_name' to testbed/assets/calico/checksums.sha256"
  else
    die "no pinned checksum for $pin_name in testbed/assets/calico/checksums.sha256 (sha256 $got). Add it after checking, or rerun with KP_ALLOW_UNPINNED=1."
  fi
  printf '%s\n' "$f"
}

# calico_operator_manifest VERSION: calico_release_manifest tigera-operator.yaml VERSION.
calico_operator_manifest() { calico_release_manifest tigera-operator.yaml "${1:-}"; }

# calicoctl_k ARGS...: calicoctl (Kubernetes datastore) against the profile's cluster,
# through the private kubeconfig. Call require_sandbox_context first.
calicoctl_k() {
  local kcfg
  [ "${_KP_SANDBOX_OK:-}" = "${KCTX:-}" ] && [ -n "${KCTX:-}" ] || die "calicoctl_k: call require_sandbox_context first"
  if [ -z "${KP_CALICOCTL:-}" ]; then
    ensure_calicoctl "${CALICO_VERSION:-}"
  fi
  kcfg="$(cluster_kubeconfig)" || die "calicoctl_k: no kubeconfig"
  DATASTORE_TYPE=kubernetes KUBECONFIG="$kcfg" "$KP_CALICOCTL" "$@"
}

# ------------------------------------------------------------------ waiting
# wait_until TIMEOUT_S INTERVAL_S CMD...: run CMD until it succeeds (0) or TIMEOUT_S
# elapses (1).
wait_until() {
  local timeout="${1:-}" interval="${2:-}" start
  case "$timeout$interval" in
    '' | *[!0-9]*) die "usage: wait_until <timeout_s> <interval_s> <cmd...>" ;;
  esac
  shift 2
  [ $# -gt 0 ] || die "usage: wait_until <timeout_s> <interval_s> <cmd...>"
  start=$SECONDS
  while :; do
    if "$@"; then
      return 0
    fi
    if [ $((SECONDS - start)) -ge "$timeout" ]; then
      return 1
    fi
    sleep "$interval"
  done
}

# ratio_state VALUE HEALTHY_MIN IMPACTED_BELOW: print healthy, degraded or impacted
# (healthy when VALUE >= HEALTHY_MIN, impacted when VALUE < IMPACTED_BELOW).
ratio_state() {
  awk -v v="$1" -v h="$2" -v i="$3" 'BEGIN { if (v + 0 >= h + 0) print "healthy"; else if (v + 0 < i + 0) print "impacted"; else print "degraded" }'
}

# ------------------------------------------------------------------ run artifacts
# emit_event FILE EVENT [KEY=VALUE | KEY:=JSON ...]: append one line to events.jsonl
# (docs/specs/data-formats.md section 7). EVENT must be one of the spec's events.
emit_event() {
  [ $# -ge 2 ] || die "usage: emit_event <file> <event> [key=value ...]"
  local file="$1" line
  shift
  line="$(kp_py "$KP_JSON_PY" event "$@")" || die "emit_event: cannot encode event '$1'"
  mkdir -p "$(dirname "$file")"
  printf '%s\n' "$line" >>"$file"
}

# _kp_tool_version NAME CMD...: print "tool_versions.NAME=<first line>" when CMD works.
_kp_tool_version() {
  local name="$1" out
  shift
  out="$("$@" 2>/dev/null | tr -d '\r' | grep -v '^[[:space:]]*$' | head -n 1)" || out=""
  if [ -n "$out" ]; then
    printf 'tool_versions.%s=%s\n' "$name" "$out"
  fi
}

# write_manifest FILE [KEY=VALUE | KEY:=JSON ...]: write a run manifest
# (docs/specs/data-formats.md section 7). Fills git_sha, git_dirty, kb_tag, the loaded
# profile's fields and tool_versions; arguments override them (dotted keys nest).
write_manifest() {
  [ $# -ge 1 ] || die "usage: write_manifest <file> [key=value ...]"
  local file="$1" sha dirty tag cni_version kindb line
  shift
  local auto=""
  sha="$(git -C "$KP_ROOT" rev-parse HEAD 2>/dev/null)" || sha=""
  if [ -n "$sha" ]; then auto="git_sha=$sha"; else auto="git_sha:=null"; fi
  if git -C "$KP_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    if [ -n "$(git -C "$KP_ROOT" status --porcelain 2>/dev/null | head -n 1)" ]; then dirty=true; else dirty=false; fi
  else
    dirty=null
  fi
  tag="$(git -C "$KP_ROOT" describe --tags --match 'kb-v*' --abbrev=0 2>/dev/null)" || tag=""
  cni_version=""
  case "${CNI:-}" in
    calico) cni_version="calico ${CALICO_VERSION:-}" ;;
    default) cni_version="kindnet (bundled with the node image)" ;;
  esac
  kindb="$(kind_bin 2>/dev/null)" || kindb=kind
  # Automatic values are PREPENDED to the caller's arguments with `set --` (no arrays under
  # bash 3.2 + set -u), so the caller's KEY=VALUE pairs come later and win. Values may span
  # lines (for example an embedded JSON document).
  local out v
  out="$(
    v="$(_kp_tool_version os uname -srm)" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version bash printf '%s' "$BASH_VERSION")" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version git git --version)" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version python "$KP_PY" --version)" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version helm helm version --short)" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version docker_server docker version --format '{{.Server.Version}}')" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version docker_client docker version --format '{{.Client.Version}}')" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version kubectl kubectl version --client)" && [ -n "$v" ] && set -- "$v" "$@"
    v="$(_kp_tool_version kind "$kindb" version)" && [ -n "$v" ] && set -- "$v" "$@"
    if [ -n "${KP_CALICOCTL:-}" ]; then set -- "tool_versions.calicoctl=$(basename "$KP_CALICOCTL")" "$@"; fi
    line="$("$kindb" version 2>/dev/null | tr -d '\r' | awk '{print $2; exit}')" || line=""
    if [ -n "$line" ]; then set -- "kind_version=$line" "$@"; fi
    if [ -n "${REQUIRED_KIND_VERSION:-}" ]; then set -- "required_kind_version=$REQUIRED_KIND_VERSION" "$@"; fi
    if [ -n "$cni_version" ]; then set -- "cni_version=$cni_version" "$@"; fi
    if [ -n "${CNI:-}" ]; then set -- "cni=$CNI" "$@"; fi
    if [ -n "${KIND_IMAGE:-}" ]; then set -- "node_image=$KIND_IMAGE" "$@"; fi
    if [ -n "${KCTX:-}" ]; then set -- "context=$KCTX" "$@"; fi
    if [ -n "${CLUSTER_NAME:-}" ]; then set -- "cluster=$CLUSTER_NAME" "$@"; fi
    if [ -n "${PROFILE:-}" ]; then set -- "profile=$PROFILE" "$@"; fi
    if [ -n "$tag" ]; then set -- "kb_tag=$tag" "$@"; fi
    set -- "$auto" "git_dirty:=$dirty" "$@"
    kp_py "$KP_JSON_PY" manifest "$@"
  )" || die "write_manifest: cannot encode the manifest"
  mkdir -p "$(dirname "$file")"
  printf '%s\n' "$out" >"$file.tmp"
  mv -f "$file.tmp" "$file"
}
