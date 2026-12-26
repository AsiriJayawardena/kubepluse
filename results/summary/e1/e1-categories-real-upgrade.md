# E1: TP/FP/FN, recall and precision (Wilson 95% CI) per category and tool (real-upgrade group)

| Category | Expected | KubePulse TP/FP/FN | KubePulse recall | KubePulse precision | Pluto TP/FP/FN | Pluto recall | Pluto precision | kubent TP/FP/FN | kubent recall | kubent precision | kubepug TP/FP/FN | kubepug recall | kubepug precision |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| api_removed | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| label_removed | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| taint_added | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| flag_removed | 1 | 1/7/0 | 1.00 [0.21, 1.00] | 0.12 [0.02, 0.47] | 0/0/1 | 0.00 [0.00, 0.79] | n/a | 0/0/1 | 0.00 [0.00, 0.79] | n/a | 0/0/1 | 0.00 [0.00, 0.79] | n/a |
| node_requirement | 1 | 1/0/0 | 1.00 [0.21, 1.00] | 1.00 [0.21, 1.00] | 0/0/1 | 0.00 [0.00, 0.79] | n/a | 0/0/1 | 0.00 [0.00, 0.79] | n/a | 0/0/1 | 0.00 [0.00, 0.79] | n/a |
| field_removed | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| default_changed | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| config_value | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| component_version | 0 | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |
| readiness | 0 | 0/2/0 | n/a | 0.00 [0.00, 0.66] | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a | 0/0/0 | n/a | n/a |

- Real kubeadm upgrades (Tier 2) whose outcomes were known before the pre-registration was frozen; never pooled with the Tier 1 tables (PREREG E1.3).
- Units are (object, category, target version) per condition; replicate runs of a condition count once (PREREG E1 M2).
- Strict scoring: every reported unit outside the scenario ground truth is a false positive.
- Pluto, kubent and kubepug scan API versions by design; their counts in other categories show what an API scanner leaves uncovered, not a defect of the tool.
