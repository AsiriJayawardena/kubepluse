#!/usr/bin/env bash
# testbed/vm/nodefacts.sh [--scenario DIR] --out FILE [VM...]: node facts over SSH for the Tier 2
# VMs (docs/specs/data-formats.md section 2, source vm-ssh), one JSON line per VM in FILE, for
# `testbed/snapshot.py --nodefacts-file FILE`. VM defaults to every VM of the cluster.
#
# Read-only: it runs testbed/vm/nodefacts-remote.sh inside each VM (as root, through vm_sh), which
# only reads files and versions, and pipes its output straight into testbed/vm/nodefacts.py, which
# redacts flag and config values exactly like the kind path and the agent before anything is
# written. It does not use the Kubernetes API, so it also works while a kubelet is down (S9, S13).
# A VM that cannot be reached gets no record (the analyzer then reports missing_facts for it,
# never a silent pass). Exit 0 when at least one record was written.
set -euo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='vm-nodefacts'
OUT=""
VMS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)
      [ $# -ge 2 ] || die "--scenario needs a directory"
      t2_use_scenario "$2"
      shift
      ;;
    --out)
      [ $# -ge 2 ] || die "--out needs a file"
      OUT="$2"
      shift
      ;;
    -*) die "usage: nodefacts.sh [--scenario DIR] --out FILE [VM...]" ;;
    *) VMS="$VMS${VMS:+ }$1" ;;
  esac
  shift
done
[ -n "$OUT" ] || die "usage: nodefacts.sh [--scenario DIR] --out FILE [VM...]"
load_vm_env
t2_require_provider_tools
[ -n "$VMS" ] || VMS="$(vm_all)"
REMOTE="$(cat "$VM_DIR/nodefacts-remote.sh")"

mkdir -p "$(dirname "$OUT")"
tmp="$OUT.tmp"
: >"$tmp"
n=0
total=0
for vm in $VMS; do
  require_vm_name "$vm"
  total=$((total + 1))
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if line="$(vm_sh "$vm" "$REMOTE" | kp_py "$(kp_native_path "$VM_DIR/nodefacts.py")" build --node "$vm" --collected-at "$ts" | tr -d '\r')" &&
    [ -n "$line" ]; then
    printf '%s\n' "$line" >>"$tmp"
    n=$((n + 1))
  else
    warn "$vm: no node facts (unreachable, or the collection failed); the analyzer will report missing_facts for it"
  fi
done
mv -f "$tmp" "$OUT"
log "$n of $total node facts records -> $OUT"
[ "$n" -gt 0 ]
