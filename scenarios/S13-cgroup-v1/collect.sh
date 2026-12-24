#!/usr/bin/env bash
# S13 evidence into DIR ($1): what booted on the worker (cgroup-mode.json: /sys/fs/cgroup's file-system
# type, the kernel parameter in /proc/cmdline, hybrid or legacy layout), the GRUB drop-in, failCgroupV1
# in its kubelet config, its kubelet systemd state, the last 200 journal lines and the first line
# matching S13_FAILURE_PATTERN (kubelet-failure.json), and nodes (wide).
set -uo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/vm/lib-vm.sh
. "$SCENARIO_DIR/../../testbed/vm/lib-vm.sh"
# shellcheck source=scenarios/S13-cgroup-v1/scenario.env
. "$SCENARIO_DIR/scenario.env"
# shellcheck source=scenarios/S13-cgroup-v1/lib-s13.sh
. "$SCENARIO_DIR/lib-s13.sh"
KP_LOG_TAG=S13-collect
t2_use_scenario "$SCENARIO_DIR"
load_vm_env
require_sandbox_context "$T2_CONTEXT"

OUT="${1:?usage: collect.sh DIR}"
mkdir -p "$OUT"
t2_kc get nodes -o wide >"$OUT/nodes-wide.txt" 2>&1 || true
set --
while IFS='=' read -r k v; do
  [ -n "$k" ] && set -- "$@" "$k=$v"
done <<MODE
$(s13_cgroup_mode "$S13_NODE" 2>/dev/null)
MODE
kp_py "$KP_JSON_PY" object --pretty --ts "node=$S13_NODE" "$@" >"$OUT/cgroup-mode.json" || true
vm_sh "$S13_NODE" "cat $S13_DROPIN 2>&1 || true" >"$OUT/grub-dropin.txt" 2>&1 || true
vm_sh "$S13_NODE" "grep -i failcgroupv1 /var/lib/kubelet/config.yaml || echo 'failCgroupV1: (absent)'" >"$OUT/kubelet-config-failcgroupv1.txt" 2>&1 || true
t2_kubelet_failure_evidence "$S13_NODE" "$OUT" "$S13_FAILURE_PATTERN"
log "evidence in $OUT"
