# E1: every input with its status (excluded and failed inputs included)

| Input | Condition | Status | Note |
|---|---|---|---|
| S1-reddit-rr/20261212T123448Z-fault/snapshot-pre | S1-reddit-rr/pre | ok |  |
| S1-reddit-rr/20261212T134325Z-fault/snapshot-pre | S1-reddit-rr/pre | ok |  |
| S1-reddit-rr/20261212T124808Z-control/snapshot-pre | S1-reddit-rr/pre | ok |  |
| S1-reddit-rr/20261212T135345Z-control/snapshot-pre | S1-reddit-rr/pre | ok |  |
| S2-removed-apis/fault-1/snapshot-pre | S2-removed-apis/pre-removed-apis | excluded | snapshot missing: results/scenarios/S2-removed-apis/fault-1/snapshot-pre has no meta.json (exclusion X1) |
| S2-removed-apis/fault-2/snapshot-pre | S2-removed-apis/pre-removed-apis | ok |  |
| S2-removed-apis/control-1/snapshot-pre | S2-removed-apis/pre-current-apis | excluded | snapshot missing: results/scenarios/S2-removed-apis/control-1/snapshot-pre has no meta.json (exclusion X1) |
| S2-removed-apis/control-2/snapshot-pre | S2-removed-apis/pre-current-apis | excluded | snapshot missing: results/scenarios/S2-removed-apis/control-2/snapshot-pre has no meta.json (exclusion X1) |
| S2-removed-apis/control-3/snapshot-pre | S2-removed-apis/pre-current-apis | ok |  |
| S2-removed-apis/manifests-removed-apis | S2-removed-apis/manifests-removed-apis | ok |  |
| S2-removed-apis/manifests-current-apis | S2-removed-apis/manifests-current-apis | ok |  |
| S3-webhook-fail-closed/fault-1/snapshot-pre | S3-webhook-fail-closed/pre | ok |  |
| S3-webhook-fail-closed/fault-2/snapshot-pre | S3-webhook-fail-closed/pre | ok |  |
| S3-webhook-fail-closed/control-1/snapshot-pre | S3-webhook-fail-closed/pre | ok |  |
| S3-webhook-fail-closed/control-2/snapshot-pre | S3-webhook-fail-closed/pre | ok |  |
| S3-webhook-fail-closed/control-1/snapshot-post | S3-webhook-fail-closed/post-two-backends | ok |  |
| S3-webhook-fail-closed/control-2/snapshot-post | S3-webhook-fail-closed/post-two-backends | excluded | snapshot missing: results/scenarios/S3-webhook-fail-closed/control-2/snapshot-post has no meta.json (exclusion X1) |
| S6-pdb-blocks-drain/dev-fault-1 | S6-pdb-blocks-drain/excluded | excluded | development run (dev- prefix); not an evaluation run (PREREG E1 exclusion X2) |
| S6-pdb-blocks-drain/fault-1/snapshot-pre | S6-pdb-blocks-drain/pre | ok |  |
| S6-pdb-blocks-drain/fault-2/snapshot-pre | S6-pdb-blocks-drain/pre | ok |  |
| S6-pdb-blocks-drain/control-1/snapshot-pre | S6-pdb-blocks-drain/pre | ok |  |
| S6-pdb-blocks-drain/control-2/snapshot-pre | S6-pdb-blocks-drain/pre | ok |  |
| S11-control-plane-taint/fault-1/snapshot-pre | S11-control-plane-taint/pre | ok |  |
| S11-control-plane-taint/fault-2/snapshot-pre | S11-control-plane-taint/pre | ok |  |
| S11-control-plane-taint/control-1/snapshot-pre | S11-control-plane-taint/pre | ok |  |
| S11-control-plane-taint/control-2/snapshot-pre | S11-control-plane-taint/pre | ok |  |
| S11-control-plane-taint/control-1/snapshot-post | S11-control-plane-taint/post-tolerated | ok |  |
| S11-control-plane-taint/control-2/snapshot-post | S11-control-plane-taint/post-tolerated | ok |  |
| S9-removed-kubelet-flag/first-fault | S9-removed-kubelet-flag/excluded | excluded | not reportable: the run recorded setup_failed (PREREG E1 exclusion X4) |
| S9-removed-kubelet-flag/fault-1 | S9-removed-kubelet-flag/excluded | excluded | not reportable: the run recorded upgrade_failed (PREREG E1 exclusion X4) |
| S9-removed-kubelet-flag/fault-2/snapshot-pre | S9-removed-kubelet-flag/pre-removed-flag | ok |  |
| S9-removed-kubelet-flag/control-1/snapshot-pre | S9-removed-kubelet-flag/pre-accepted-flag | ok |  |
| S10-clean-upgrade/control-1/snapshot-pre | S10-clean-upgrade/pre-clean | ok |  |
| S13-cgroup-v1/fault-1 | S13-cgroup-v1/excluded | excluded | not reportable: kubeadm's preflight stopped the worker's upgrade, upgrade_failed (PREREG E1 exclusion X4) |
| S13-cgroup-v1/fault-ignorepreflight-1/snapshot-pre | S13-cgroup-v1/pre-cgroup-v1 | ok |  |
| S13-cgroup-v1/control-1/snapshot-pre | S13-cgroup-v1/pre-cgroup-v2 | ok |  |

- Exclusions follow PREREG E1 X1-X4 only.
