# E1: KubePulse true positives, KB id and severity against the ground truth

| Condition | Input | Kind | Name | Expected KB id | Same KB id | Severity | Minimum | Meets minimum |
|---|---|---|---|---|---|---|---|---|
| S1-reddit-rr/pre | S1-reddit-rr/20261212T123448Z-fault/snapshot-pre | BGPPeer | peer-with-route-reflectors | k8s-1.24-kubeadm-master-label-removed | yes | critical | high | yes |
| S1-reddit-rr/pre | S1-reddit-rr/20261212T134325Z-fault/snapshot-pre | BGPPeer | peer-with-route-reflectors | k8s-1.24-kubeadm-master-label-removed | yes | critical | high | yes |
| S1-reddit-rr/pre | S1-reddit-rr/20261212T124808Z-control/snapshot-pre | BGPPeer | peer-with-route-reflectors | k8s-1.24-kubeadm-master-label-removed | yes | critical | high | yes |
| S1-reddit-rr/pre | S1-reddit-rr/20261212T135345Z-control/snapshot-pre | BGPPeer | peer-with-route-reflectors | k8s-1.24-kubeadm-master-label-removed | yes | critical | high | yes |
| S11-control-plane-taint/pre | S11-control-plane-taint/fault-1/snapshot-pre | DaemonSet | s11-agent | k8s-1.24-kubeadm-control-plane-taint-added | yes | medium | medium | yes |
| S11-control-plane-taint/pre | S11-control-plane-taint/fault-2/snapshot-pre | DaemonSet | s11-agent | k8s-1.24-kubeadm-control-plane-taint-added | yes | medium | medium | yes |
| S11-control-plane-taint/pre | S11-control-plane-taint/control-1/snapshot-pre | DaemonSet | s11-agent | k8s-1.24-kubeadm-control-plane-taint-added | yes | medium | medium | yes |
| S11-control-plane-taint/pre | S11-control-plane-taint/control-2/snapshot-pre | DaemonSet | s11-agent | k8s-1.24-kubeadm-control-plane-taint-added | yes | medium | medium | yes |
| S13-cgroup-v1/pre-cgroup-v1 | S13-cgroup-v1/fault-ignorepreflight-1/snapshot-pre | Node | kubepulse-t2-s13-w1 | k8s-1.35-cgroup-v1-unsupported | yes | critical | critical | yes |
| S2-removed-apis/manifests-removed-apis | S2-removed-apis/manifests-removed-apis | CronJob | s2-nightly | k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed | yes | medium | medium | yes |
| S2-removed-apis/manifests-removed-apis | S2-removed-apis/manifests-removed-apis | PodDisruptionBudget | s2-web | k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed | yes | medium | medium | yes |
| S2-removed-apis/manifests-removed-apis | S2-removed-apis/manifests-removed-apis | PodSecurityPolicy | s2-restricted | k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed | yes | high | medium | yes |
| S2-removed-apis/pre-removed-apis | S2-removed-apis/fault-2/snapshot-pre | CronJob | s2-nightly | k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed | yes | medium | medium | yes |
| S2-removed-apis/pre-removed-apis | S2-removed-apis/fault-2/snapshot-pre | PodDisruptionBudget | s2-web | k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed | yes | medium | medium | yes |
| S2-removed-apis/pre-removed-apis | S2-removed-apis/fault-2/snapshot-pre | PodSecurityPolicy | s2-restricted | k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed | yes | high | medium | yes |
| S3-webhook-fail-closed/pre | S3-webhook-fail-closed/fault-1/snapshot-pre | ValidatingWebhookConfiguration | s3-fail-closed | readiness-webhook-fail-closed | yes | medium | medium | yes |
| S3-webhook-fail-closed/pre | S3-webhook-fail-closed/fault-2/snapshot-pre | ValidatingWebhookConfiguration | s3-fail-closed | readiness-webhook-fail-closed | yes | medium | medium | yes |
| S3-webhook-fail-closed/pre | S3-webhook-fail-closed/control-1/snapshot-pre | ValidatingWebhookConfiguration | s3-fail-closed | readiness-webhook-fail-closed | yes | medium | medium | yes |
| S3-webhook-fail-closed/pre | S3-webhook-fail-closed/control-2/snapshot-pre | ValidatingWebhookConfiguration | s3-fail-closed | readiness-webhook-fail-closed | yes | medium | medium | yes |
| S6-pdb-blocks-drain/pre | S6-pdb-blocks-drain/fault-1/snapshot-pre | PodDisruptionBudget | s6-critical | readiness-pdb-blocks-drain | yes | medium | medium | yes |
| S6-pdb-blocks-drain/pre | S6-pdb-blocks-drain/fault-2/snapshot-pre | PodDisruptionBudget | s6-critical | readiness-pdb-blocks-drain | yes | medium | medium | yes |
| S6-pdb-blocks-drain/pre | S6-pdb-blocks-drain/control-1/snapshot-pre | PodDisruptionBudget | s6-critical | readiness-pdb-blocks-drain | yes | medium | medium | yes |
| S6-pdb-blocks-drain/pre | S6-pdb-blocks-drain/control-2/snapshot-pre | PodDisruptionBudget | s6-critical | readiness-pdb-blocks-drain | yes | medium | medium | yes |
| S9-removed-kubelet-flag/pre-removed-flag | S9-removed-kubelet-flag/fault-2/snapshot-pre | Node | kubepulse-t2-s9-w1 | k8s-1.34-kubelet-register-schedulable-flag-removed | yes | high | high | yes |

- Reported only; severity does not change TP (PREREG E1 M4).
