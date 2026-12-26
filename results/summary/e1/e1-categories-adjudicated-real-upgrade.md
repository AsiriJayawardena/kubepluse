# E1: precision after the author's adjudication of unplanned units (real-upgrade group)

| Category | KubePulse TP/FP/FN | KubePulse unclear | KubePulse precision | Pluto TP/FP/FN | Pluto unclear | Pluto precision | kubent TP/FP/FN | kubent unclear | kubent precision | kubepug TP/FP/FN | kubepug unclear | kubepug precision |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| api_removed | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| label_removed | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| taint_added | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| flag_removed | 1/7/0 | 0 | 0.12 [0.02, 0.47] | 0/0/1 | 0 | n/a | 0/0/1 | 0 | n/a | 0/0/1 | 0 | n/a |
| node_requirement | 1/0/0 | 0 | 1.00 [0.21, 1.00] | 0/0/1 | 0 | n/a | 0/0/1 | 0 | n/a | 0/0/1 | 0 | n/a |
| field_removed | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| default_changed | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| config_value | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| component_version | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |
| readiness | 0/2/0 | 0 | 0.00 [0.00, 0.66] | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a | 0/0/0 | 0 | n/a |

- Real kubeadm upgrades (Tier 2) whose outcomes were known before the pre-registration was frozen; never pooled with the Tier 1 tables (PREREG E1.3).
- true_risk counts as TP, false_alarm as FP; unclear is left out of both (PREREG E1 M5).
