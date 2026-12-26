# E1: false positives on negative conditions (the scenario's risk is absent) (real-upgrade group)

| Category | KubePulse | Pluto | kubent | kubepug |
|---|---|---|---|---|
| api_removed | 0 | 0 | 0 | 0 |
| label_removed | 0 | 0 | 0 | 0 |
| taint_added | 0 | 0 | 0 | 0 |
| flag_removed | 5 | 0 | 0 | 0 |
| node_requirement | 0 | 0 | 0 | 0 |
| field_removed | 0 | 0 | 0 | 0 |
| default_changed | 0 | 0 | 0 | 0 |
| config_value | 0 | 0 | 0 | 0 |
| component_version | 0 | 0 | 0 | 0 |
| readiness | 1 | 0 | 0 | 0 |

- Real kubeadm upgrades (Tier 2) whose outcomes were known before the pre-registration was frozen; never pooled with the Tier 1 tables (PREREG E1.3).
- Negative conditions: S10-clean-upgrade/pre-clean, S13-cgroup-v1/pre-cgroup-v2, S9-removed-kubelet-flag/pre-accepted-flag
