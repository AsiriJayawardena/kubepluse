# shellcheck shell=bash
# testbed/vm/nodefacts-remote.sh: READ-ONLY node facts collector. testbed/vm/nodefacts.sh sends this
# file's text to a Tier 2 VM and runs it there as root (vm_sh); it is never run on the host.
#
# It only reads (cat, ls, stat -f, uname -r, `kubelet --version`, `containerd --version`) and prints
# one tab-separated line per item:
#   KPNF1 <op> <path or id> <exit code> <base64 of the output>      op: stat | cat | ls | cmd
# testbed/snapshot.py (nodefacts_from_vm_bundle, through testbed/vm/nodefacts.py) turns the lines
# into one redacted NodeFacts record (docs/specs/data-formats.md section 2, source vm-ssh). Raw file
# content travels only through the SSH pipe into that parser; it is never written to disk.
#
# The files and the selection rules are those of testbed/snapshot.py (NodeProbe) and
# agent/internal/facts (HostPaths): /sys/fs/cgroup's file-system type; kubelet flags from
# /var/lib/kubelet/kubeadm-flags.env and /etc/default/kubelet; /var/lib/kubelet/config.yaml; static
# pods in /etc/kubernetes/manifests (*.yaml, *.yml, *.json with safe names); in /etc/cni/net.d only
# the FIRST *.conf, *.conflist or *.json in byte order is read (calico-kubeconfig, which holds a
# token, is never opened); boot_id; /proc/modules. Files over 1 MiB count as unreadable.
# Unlike the agent, the kernel, OS image, kubelet and containerd versions come from the host itself
# (uname -r, /etc/os-release, the installed binaries), so they are known while the kubelet is down.
#
# KPNF_ROOT (default empty) prefixes every path. testbed/tests/run.sh runs this script against
# agent/internal/facts/testdata/rootfs/cp-v2 to check parity with the agent's golden record.
set -u
R="${KPNF_ROOT:-}"
LC_ALL=C
export LC_ALL
KPNF_MAX_BYTES=1048576
KPNF_SAFE='^[A-Za-z0-9][A-Za-z0-9._-]*$'

kpnf_b64() { base64 | tr -d '\n'; }
kpnf_emit() { printf 'KPNF1\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4"; }

kpnf_cat() { # path
  local f="$R$1" size
  if [ ! -f "$f" ] || [ ! -r "$f" ]; then
    kpnf_emit cat "$1" 1 ""
    return 0
  fi
  case "$1" in
    /proc/*) ;; # pseudo-files report size 0
    *)
      size="$(wc -c <"$f" | tr -d ' ')"
      if [ "${size:-0}" -gt "$KPNF_MAX_BYTES" ]; then
        kpnf_emit cat "$1" 1 ""
        return 0
      fi
      ;;
  esac
  kpnf_emit cat "$1" 0 "$(kpnf_b64 <"$f")"
}

kpnf_ls() { # dir
  if [ -d "$R$1" ]; then
    kpnf_emit ls "$1" 0 "$(ls -1 "$R$1" 2>/dev/null | kpnf_b64)"
  else
    kpnf_emit ls "$1" 2 "$(printf 'ls: cannot access: No such file or directory' | kpnf_b64)"
  fi
}

kpnf_names() { ls -1 "$R$1" 2>/dev/null | sort | grep -E "$KPNF_SAFE" || true; }

kpnf_cmd() { # id cmd...
  local id="$1" out rc
  shift
  out="$("$@" 2>/dev/null)"
  rc=$?
  kpnf_emit cmd "$id" "$rc" "$(printf '%s' "$out" | kpnf_b64)"
}

kpnf_out="$(stat -fc %T "$R/sys/fs/cgroup" 2>/dev/null)"
kpnf_rc=$?
kpnf_emit stat /sys/fs/cgroup "$kpnf_rc" "$(printf '%s' "$kpnf_out" | kpnf_b64)"

kpnf_cat /var/lib/kubelet/kubeadm-flags.env
kpnf_cat /etc/default/kubelet
kpnf_cat /var/lib/kubelet/config.yaml

kpnf_ls /etc/kubernetes/manifests
for kpnf_n in $(kpnf_names /etc/kubernetes/manifests); do
  case "$kpnf_n" in *.yaml | *.yml | *.json) kpnf_cat "/etc/kubernetes/manifests/$kpnf_n" ;; esac
done

kpnf_ls /etc/cni/net.d
for kpnf_n in $(kpnf_names /etc/cni/net.d); do
  case "$kpnf_n" in
    *.conf | *.conflist | *.json)
      kpnf_cat "/etc/cni/net.d/$kpnf_n"
      break
      ;;
  esac
done

kpnf_cat /proc/sys/kernel/random/boot_id
kpnf_cat /proc/modules
kpnf_cat /etc/os-release
kpnf_cmd uname_r uname -r
kpnf_cmd kubelet_version kubelet --version
kpnf_cmd containerd_version containerd --version
