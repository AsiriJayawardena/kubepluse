# shellcheck shell=bash
# S13 helper, sourced by inject.sh, control.sh and collect.sh (never run). It acts only through
# vm_sh from testbed/vm/lib-vm.sh, which refuses VM names other than kubepulse-t2-*.

S13_DROPIN=/etc/default/grub.d/99-kubepulse-cgroup.cfg

# Run as root on the worker; @VALUE@ is 0 or 1. Writes the GRUB drop-in, regenerates grub.cfg and
# checks that the parameter is in it, then prints the current boot id.
# shellcheck disable=SC2016 # expanded by the VM's shell, not here
S13_GRUB_SCRIPT='set -eu
value=@VALUE@
f=@DROPIN@
mkdir -p /etc/default/grub.d
printf "%s\n" "# kubepulse S13 (scenarios/S13-cgroup-v1): cgroup hierarchy from the next boot on" \
  "GRUB_CMDLINE_LINUX=\"\$GRUB_CMDLINE_LINUX systemd.unified_cgroup_hierarchy=$value\"" >"$f"
update-grub >/dev/null 2>&1
grep -q "systemd.unified_cgroup_hierarchy=$value" /boot/grub/grub.cfg
cat /proc/sys/kernel/random/boot_id'

# Run as root on the worker: what booted (JSON-friendly key=value lines).
# shellcheck disable=SC2016 # expanded by the VM's shell, not here
S13_MODE_SCRIPT='fs="$(stat -fc %T /sys/fs/cgroup 2>/dev/null || echo unknown)"
param="$(grep -o "systemd.unified_cgroup_hierarchy=[^ ]*" /proc/cmdline || echo none)"
if [ -d /sys/fs/cgroup/unified ]; then layout=hybrid; elif [ "$fs" = cgroup2fs ]; then layout=unified; else layout=legacy; fi
printf "fs_type=%s\ncmdline_param=%s\nlayout=%s\nboot_id=%s\n" "$fs" "$param" "$layout" "$(cat /proc/sys/kernel/random/boot_id)"'

# s13_cgroup_mode VM: prints fs_type=, cmdline_param=, layout=, boot_id= lines.
s13_cgroup_mode() { vm_sh "$1" "$S13_MODE_SCRIPT" | tr -d '\r'; }

# s13_set_cgroup_hierarchy VM VALUE: the one state change of the fault (0) and the control (1):
# the GRUB drop-in, update-grub, a reboot, and a wait until VM is back with a new boot id and the
# expected cgroup file system (tmpfs for 0, cgroup2fs for 1).
s13_set_cgroup_hierarchy() {
  local vm="$1" value="$2" old new want script mode
  case "$value" in 0) want=tmpfs ;; 1) want=cgroup2fs ;; *) die "s13_set_cgroup_hierarchy: value must be 0 or 1" ;; esac
  script="${S13_GRUB_SCRIPT//@VALUE@/$value}"
  script="${script//@DROPIN@/$S13_DROPIN}"
  log "$vm: systemd.unified_cgroup_hierarchy=$value in $S13_DROPIN, update-grub"
  old="$(vm_sh "$vm" "$script" | tr -d '\r' | tail -n 1)"
  [ -n "$old" ] || die "$vm: the GRUB edit did not complete"
  log "$vm: reboot (boot id before: $old)"
  vm_sh "$vm" 'systemd-run --on-active=3 /bin/systemctl reboot >/dev/null 2>&1' || die "$vm: cannot schedule the reboot"
  sleep 20
  s13_rebooted() {
    new="$(vm_sh "$vm" 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null | tr -d '\r')" || return 1
    [ -n "$new" ] && [ "$new" != "$old" ]
  }
  wait_until "$S13_REBOOT_TIMEOUT_S" 10 s13_rebooted || die "$vm did not come back with a new boot id within ${S13_REBOOT_TIMEOUT_S}s"
  mode="$(s13_cgroup_mode "$vm")"
  log "$vm booted: $(printf '%s' "$mode" | tr '\n' ' ')"
  case "$mode" in
    *"fs_type=$want"*) ;;
    *) die "$vm: /sys/fs/cgroup is not $want after the reboot (systemd.unified_cgroup_hierarchy=$value did not take effect)" ;;
  esac
}
