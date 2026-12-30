# shellcheck shell=bash
# c08: the app's own seccomp profile on every node of the loaded profile's cluster, where the kubelet looks for
# it. Sourced by setup.sh and remediate/fault.sh.

install_profile() {
  local node
  for node in $(kind_nodes); do
    docker exec "$node" mkdir -p "$SECCOMP_DIR/profiles" || return 1
    docker exec -i "$node" tee "$SECCOMP_DIR/profiles/disk-inspector.json" <"$CASE_DIR/disk-inspector.json" >/dev/null || return 1
  done
}
