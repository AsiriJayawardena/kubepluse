# E1: TP/FP/FN per scenario condition and tool (all scored categories)

| Scenario | Group | Condition | Runs | Negative | Target | Expected | KubePulse | Pluto | kubent | kubepug |
|---|---|---|---|---|---|---|---|---|---|---|
| S1-reddit-rr | tier1 | pre | 4 | no | 1.24 | 1 | 1/0/0 | 0/0/1 | 0/0/1 | 0/0/1 |
| S10-clean-upgrade | real-upgrade | pre-clean | 1 | yes | 1.35 | 0 | 0/3/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S11-control-plane-taint | tier1 | post-tolerated | 2 | yes | 1.24 | 0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S11-control-plane-taint | tier1 | pre | 4 | no | 1.24 | 1 | 1/0/0 | 0/0/1 | 0/0/1 | 0/0/1 |
| S13-cgroup-v1 | real-upgrade | pre-cgroup-v1 | 1 | no | 1.35 | 1 | 1/3/0 | 0/0/1 | 0/0/1 | 0/0/1 |
| S13-cgroup-v1 | real-upgrade | pre-cgroup-v2 | 1 | yes | 1.35 | 0 | 0/3/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S2-removed-apis | tier1 | manifests-current-apis | 1 | yes | 1.25 | 0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S2-removed-apis | tier1 | manifests-removed-apis | 1 | no | 1.25 | 3 | 3/0/0 | 3/0/0 | 3/0/0 | 2/0/1 |
| S2-removed-apis | tier1 | pre-current-apis | 1 | yes | 1.25 | 0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S2-removed-apis | tier1 | pre-removed-apis | 1 | no | 1.25 | 3 | 3/0/0 | 3/0/0 | 3/0/0 | 2/0/1 |
| S3-webhook-fail-closed | tier1 | post-two-backends | 1 | yes | 1.32 | 0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S3-webhook-fail-closed | tier1 | pre | 4 | no | 1.32 | 1 | 1/0/0 | 0/0/1 | 0/0/1 | 0/0/1 |
| S6-pdb-blocks-drain | tier1 | pre | 4 | no | 1.32 | 1 | 1/0/0 | 0/0/1 | 0/0/1 | 0/0/1 |
| S9-removed-kubelet-flag | real-upgrade | pre-accepted-flag | 1 | yes | 1.34 | 0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| S9-removed-kubelet-flag | real-upgrade | pre-removed-flag | 1 | no | 1.34 | 1 | 1/0/0 | 0/0/1 | 0/0/1 | 0/0/1 |

- A condition is one configuration state; its runs are replicates (PREREG E1 units).
