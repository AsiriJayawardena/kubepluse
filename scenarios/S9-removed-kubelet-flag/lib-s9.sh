# shellcheck shell=bash
# S9 helper, sourced by inject.sh and control.sh (never run). It acts only through vm_sh from
# testbed/vm/lib-vm.sh, which refuses VM names other than kubepulse-t2-*.

# The script run as root on the worker. @FLAG@ is replaced by a checked flag. It appends the flag to
# KUBELET_KUBEADM_ARGS in kubeadm's flags file (once) and restarts the kubelet, which re-reads it.
# shellcheck disable=SC2016 # expanded by the VM's shell, not here
S9_SET_FLAG_SCRIPT='set -eu
f=/var/lib/kubelet/kubeadm-flags.env
flag=@FLAG@
grep -q "^KUBELET_KUBEADM_ARGS=\"" "$f"
if ! grep -qF -- "$flag" "$f"; then
  sed -i "s|^KUBELET_KUBEADM_ARGS=\"\(.*\)\"\$|KUBELET_KUBEADM_ARGS=\"\1 $flag\"|" "$f"
fi
grep -qF -- "$flag" "$f"
systemctl restart kubelet'

# s9_add_kubelet_flag VM FLAG: one state change, the same for the fault and the control.
s9_add_kubelet_flag() {
  local vm="$1" flag="$2"
  case "$flag" in
    --[a-z]*=*) ;;
    *) die "s9_add_kubelet_flag: '$flag' is not --name=value" ;;
  esac
  case "$flag" in
    *[!A-Za-z0-9=._-]*) die "s9_add_kubelet_flag: unexpected characters in '$flag'" ;;
  esac
  log "$vm: $flag into /var/lib/kubelet/kubeadm-flags.env, then restart the kubelet"
  vm_sh "$vm" "${S9_SET_FLAG_SCRIPT//@FLAG@/$flag}"
}
