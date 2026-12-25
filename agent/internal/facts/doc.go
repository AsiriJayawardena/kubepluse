// Package facts collects the node's kubepulse-nodefacts/v1 record (docs/specs/data-formats.md
// §2) from read-only host mounts and Node status.nodeInfo, redacts key and token flag values, and
// publishes it as the status of the NodeFacts object named after the node: at start, every
// agent.facts.intervalMinutes, and as soon as a check (every minute) sees boot_id or the kubelet
// version change (docs/specs/crds.md, "NodeFacts"). It writes only when the content, everything
// but collected_at, differs from what the object holds.
//
// Sources, as docs/specs/agent-protocol.md allows them:
//
//	kernel, os_image, runtime, kubelet.version  Node status.nodeInfo (API; no CRI socket)
//	cgroup                                      statfs of the /sys/fs/cgroup mount
//	kubelet.config                              /var/lib/kubelet/config.yaml (redacted)
//	kubelet.flags                               /var/lib/kubelet/kubeadm-flags.env, /etc/default/kubelet (redacted)
//	kubelet.flag_files                          the same files: one {file, var, flags} item per assignment
//	static_pods                                 /etc/kubernetes/manifests/*.{yaml,yml,json} (flags redacted)
//	cni                                         names in /etc/cni/net.d; mtu from the first config file
//	boot_id                                     /proc/sys/kernel/random/boot_id
//	kernel_modules                              the container's own /proc/modules (kernel-global)
//
// Redaction ports core/kubepulse/snapshot/nodefacts.py exactly; the collection mirrors
// testbed/snapshot.py, so a record does not depend on which collector produced it.
package facts
