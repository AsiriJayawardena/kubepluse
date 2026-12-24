#!/usr/bin/env bash
# testbed/vm/node-prep.sh: runs INSIDE a Tier 2 VM (Ubuntu 22.04) as root, via vm_prep in
# lib-vm.sh. UNTESTED against real VMs. Pins arrive as environment variables from vm.env and
# testbed/vm/k8s-binaries.sha256.
#
#   node-prep.sh base                          containerd (then held), kernel settings, crictl,
#                                              CNI plugins, kubelet unit and kubeadm drop-in
#   node-prep.sh binaries VERSION NAME...      install kubeadm/kubelet/kubectl VERSION into
#                                              /usr/local/bin, checked against the pinned sha256
#                                              (PIN_KUBEADM, PIN_KUBELET, PIN_KUBECTL), which must
#                                              also match the .sha256 dl.k8s.io publishes on the day
set -euo pipefail

BIN_DIR=/usr/local/bin
log() { printf '[node-prep %s] %s\n' "$(hostname)" "$*" >&2; }
die() {
  log "ERROR: $*"
  exit 1
}
[ "$(id -u)" = 0 ] || die "run as root"
case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64) ARCH=arm64 ;;
  *) die "unsupported architecture $(uname -m)" ;;
esac

fetch_verified() { # url dest sha256
  local url="$1" dest="$2" want="$3" got
  curl -fsSL --retry 5 --retry-delay 5 -o "$dest.part" "$url" || die "download failed: $url"
  got="$(sha256sum "$dest.part" | awk '{print $1}')"
  [ "$got" = "$want" ] || {
    rm -f "$dest.part"
    die "checksum mismatch for $url: want $want, got $got"
  }
  mv -f "$dest.part" "$dest"
}

pin_for_arch() { # amd64-pin
  [ "$ARCH" = amd64 ] || die "no pinned checksum for $ARCH; add arm64 pins to testbed/vm/vm.env first"
  printf '%s\n' "$1"
}

cmd_base() {
  : "${CRICTL_VERSION:?}" "${CNI_PLUGINS_VERSION:?}" "${K8S_RELEASE_TEMPLATES:?}"
  # Cloud images run cloud-init (and its apt runs) on first boot; wait for it, and wait for the
  # dpkg lock rather than failing on it (apt >= 1.9.11, Ubuntu 22.04 ships 2.4).
  if command -v cloud-init >/dev/null 2>&1; then cloud-init status --wait >/dev/null 2>&1 || true; fi
  log "packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get -o DPkg::Lock::Timeout=600 update -q
  apt-get -o DPkg::Lock::Timeout=600 install -y -q containerd conntrack socat ebtables ethtool iptables curl ca-certificates
  # Keep the runtime fixed for the whole run: unattended upgrades must not replace it mid-upgrade.
  apt-mark hold containerd >/dev/null
  log "containerd $(dpkg-query -W -f='${Version}' containerd 2>/dev/null) (held)"

  log "kernel modules, sysctls, swap"
  printf 'overlay\nbr_netfilter\n' >/etc/modules-load.d/k8s.conf
  modprobe overlay
  modprobe br_netfilter
  printf 'net.bridge.bridge-nf-call-iptables = 1\nnet.bridge.bridge-nf-call-ip6tables = 1\nnet.ipv4.ip_forward = 1\n' >/etc/sysctl.d/99-kubernetes.conf
  sysctl --system >/dev/null
  swapoff -a
  sed -i '/\sswap\s/s/^/#/' /etc/fstab

  log "containerd with the systemd cgroup driver"
  mkdir -p /etc/containerd
  containerd config default >/etc/containerd/config.toml
  sed -i 's/SystemdCgroup = false/SystemdCgroup = true/' /etc/containerd/config.toml
  systemctl restart containerd
  systemctl enable containerd

  log "crictl $CRICTL_VERSION"
  fetch_verified "https://github.com/kubernetes-sigs/cri-tools/releases/download/$CRICTL_VERSION/crictl-$CRICTL_VERSION-linux-$ARCH.tar.gz" \
    /tmp/crictl.tgz "$(pin_for_arch "${CRICTL_SHA256_AMD64:?}")"
  tar -C "$BIN_DIR" -xzf /tmp/crictl.tgz crictl
  printf 'runtime-endpoint: unix:///run/containerd/containerd.sock\n' >/etc/crictl.yaml

  log "CNI plugins $CNI_PLUGINS_VERSION"
  mkdir -p /opt/cni/bin
  fetch_verified "https://github.com/containernetworking/plugins/releases/download/$CNI_PLUGINS_VERSION/cni-plugins-linux-$ARCH-$CNI_PLUGINS_VERSION.tgz" \
    /tmp/cni.tgz "$(pin_for_arch "${CNI_PLUGINS_SHA256_AMD64:?}")"
  tar -C /opt/cni/bin -xzf /tmp/cni.tgz

  log "kubelet unit and kubeadm drop-in (kubernetes/release $K8S_RELEASE_TEMPLATES)"
  local base="https://raw.githubusercontent.com/kubernetes/release/$K8S_RELEASE_TEMPLATES/cmd/krel/templates/latest"
  fetch_verified "$base/kubelet/kubelet.service" /tmp/kubelet.service "${KUBELET_SERVICE_SHA256:?}"
  fetch_verified "$base/kubeadm/10-kubeadm.conf" /tmp/10-kubeadm.conf "${KUBEADM_DROPIN_SHA256:?}"
  sed "s:/usr/bin:$BIN_DIR:g" /tmp/kubelet.service >/etc/systemd/system/kubelet.service
  mkdir -p /etc/systemd/system/kubelet.service.d
  sed "s:/usr/bin:$BIN_DIR:g" /tmp/10-kubeadm.conf >/etc/systemd/system/kubelet.service.d/10-kubeadm.conf
  systemctl daemon-reload
  systemctl enable kubelet
}

cmd_binaries() {
  local version="${1:?version}" name want published
  shift
  [ $# -gt 0 ] || die "binaries VERSION NAME..."
  [ "$ARCH" = amd64 ] || die "no pinned checksums for $ARCH; add arm64 pins to testbed/vm/k8s-binaries.sha256 first"
  for name in "$@"; do
    case "$name" in
      kubeadm) want="${PIN_KUBEADM:-}" ;;
      kubelet) want="${PIN_KUBELET:-}" ;;
      kubectl) want="${PIN_KUBECTL:-}" ;;
      *) die "unknown binary $name" ;;
    esac
    [ ${#want} -eq 64 ] || die "no pinned sha256 for $name $version (testbed/vm/k8s-binaries.sha256)"
    published="$(curl -fsSL --retry 5 "https://dl.k8s.io/release/$version/bin/linux/$ARCH/$name.sha256" | awk '{print $1}')" || published=""
    if [ -z "$published" ]; then
      log "WARN: could not fetch the published sha256 of $name $version; using the pin alone"
    elif [ "$published" != "$want" ]; then
      die "the pinned sha256 of $name $version ($want) differs from the one dl.k8s.io publishes today ($published). Check both before changing testbed/vm/k8s-binaries.sha256."
    fi
    log "$name $version"
    fetch_verified "https://dl.k8s.io/release/$version/bin/linux/$ARCH/$name" "/tmp/$name" "$want"
    install -m 0755 "/tmp/$name" "$BIN_DIR/$name"
  done
}

case "${1:-}" in
  base) cmd_base ;;
  binaries)
    shift
    cmd_binaries "$@"
    ;;
  *) die "usage: node-prep.sh base | binaries VERSION NAME..." ;;
esac
