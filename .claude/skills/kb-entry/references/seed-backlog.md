# Seed backlog: candidate KB entries (all UNVERIFIED)

These candidates come from general knowledge, not from opened sources. Confirm every item against the primary source before it becomes an entry, and expect some details here to be wrong. The systematic sweep in `kb/inventory/` replaces this list.

## Version changes

| Minor | Component | Candidate | Likely check kind |
|---|---|---|---|
| 1.24 | kubeadm | `node-role.kubernetes.io/master` label removed from control-plane nodes (KEP-2067; drives S1) | `selector_depends_on_label` |
| 1.24 | kubeadm | `node-role.kubernetes.io/control-plane:NoSchedule` taint added (S11) | `toleration_missing_for_taint` |
| 1.24 | kubelet | dockershim removed; `docker://` runtimes stop working | `node_requirement` (containerRuntimeVersion) |
| 1.24 | kube-controller-manager | Service-account token Secrets no longer auto-generated | `manual` or `default_changed` (partial) |
| 1.25 | kube-apiserver | `policy/v1beta1` PodSecurityPolicy removed | `api_removed` |
| 1.25 | kube-apiserver | `batch/v1beta1` CronJob, `policy/v1beta1` PodDisruptionBudget, `autoscaling/v2beta1` HPA, `discovery.k8s.io/v1beta1` EndpointSlice, `events.k8s.io/v1beta1` Event, `node.k8s.io/v1beta1` RuntimeClass removed | `api_removed` (one entry each) |
| 1.25 | kubeadm | `node-role.kubernetes.io/master` taint removed | `taint_removed` (low) |
| 1.26 | kube-apiserver | `flowcontrol.apiserver.k8s.io/v1beta1` and `autoscaling/v2beta2` HPA removed | `api_removed` |
| 1.27 | kube-apiserver | `storage.k8s.io/v1beta1` CSIStorageCapacity removed | `api_removed` |
| 1.27 | other | Images from the frozen k8s.gcr.io registry (date-driven) | `manual` or `config_value` |
| 1.29 | kube-apiserver | `flowcontrol.apiserver.k8s.io/v1beta2` removed | `api_removed` |
| 1.29 | kube-controller-manager | Unused legacy service-account tokens labelled invalid, then purged | `manual` |
| 1.31 | kubelet | cgroup v1 support in maintenance mode | `deprecation_warning` |
| 1.32 | kube-apiserver | `flowcontrol.apiserver.k8s.io/v1beta3` removed | `api_removed` |
| 1.33 | kube-apiserver | Endpoints API deprecated in favour of EndpointSlices | `deprecation_warning` |
| 1.35 | kubelet | cgroup v1 unsupported by default (KEP-5573; S13) | `node_requirement` (node_facts) |
| 1.35 | kube-proxy | IPVS mode deprecated (KEP-5495) | `config_value` on the kube-proxy ConfigMap `mode` |
| 1.35 | kubelet | Last release supporting containerd 1.x (early warning) | `node_requirement`, `low` |
| 1.39 (was 1.36; deferred in CHANGELOG-1.36, 1.37 and 1.38) | kubelet | containerd ≥ 2.0 required (S12) | `node_requirement` (containerRuntimeVersion) |
| various | kubelet | Removed kubelet flags (S9). Pick from each CHANGELOG | `flag_removed` |

Sources already located (2026-12-11) for the 1.24 label and taint, 1.35 cgroup v1 and 1.36 containerd entries:
- kubernetes-dev announcement: https://groups.google.com/g/kubernetes-dev/c/eFqHPdwv2i0
- KEP-2067
- kOps 1.24 notes: https://kops.sigs.k8s.io/releases/1.24-NOTES/
- Kubernetes v1.35 sneak peek: https://kubernetes.io/blog/2025/11/26/kubernetes-v1-35-sneak-peek/
- CRI cgroup-driver lookup GA post: https://kubernetes.io/blog/2025/09/12/kubernetes-v1-34-cri-cgroup-driver-lookup-now-ga/
- ACK 1.35 release notes (vendor)

## Add-on matrices

Calico, Cilium, CoreDNS (kubeadm-bundled versions per minor), ingress-nginx and metrics-server: one `component_version` entry each, built from the vendor's official support or compatibility page.

## Readiness rules

- `readiness-pdb-blocks-drain`: a PDB allows zero disruptions (S6).
- `readiness-webhook-fail-single-backend`: a `failurePolicy: Fail` webhook with a fragile backend (S3).
- Candidates to evaluate: a single-replica control-plane add-on without a PDB; DaemonSets with `maxUnavailable: 0`; a `system-node-critical` workload pinned to one node.
