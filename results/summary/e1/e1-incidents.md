# E1: held-out incident study, one row per public outage

| Incident | Upgrade | Trigger category | Label | Check kind needed | KubePulse | Pluto | kubent | kubepug |
|---|---|---|---|---|---|---|---|---|
| H01 loveholidays: ingress lost after a GKE upgrade | 1.10 to 1.12 | none fits | model_gap | - | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H02 DFDS: CoreDNS crash-looped after the EKS 1.14 upgrade | 1.13 to 1.14 | component_version | kb_gap | component_version | 0 on trigger, 0 in all | 0 on trigger, 1 in all | 0 on trigger, 3 in all | 0 on trigger, 1 in all |
| H03 DFDS: KIAM down after a chart upgrade renamed an argument | add-on on 1.17 | flag_removed | kb_gap | config_value | 0 on trigger, 0 in all | 0 on trigger, 4 in all | 0 on trigger, 4 in all | 0 on trigger, 4 in all |
| H04 DFDS: logins broke after the move to Traefik v2 | add-on on 1.20 | default_changed | model_gap | - | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H05 GKE: pods stuck after upgrading Calico clusters to 1.22 or later | 1.21 to 1.22 | component_version | kb_gap | component_version | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H06 GKE Autopilot: partner workloads blocked after upgrading to 1.23 | 1.22 to 1.23 | none fits | model_gap | - | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H07 2i2c: ingress-nginx chart upgrade on Kubernetes 1.19 | add-on on 1.19 | component_version | kb_gap | component_version | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H08 CircleCI: kubelet and kube-proxy at different versions during an upgrade | 1.23 to 1.24 | component_version | kb_gap | component_version | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H09 Raytha: no traffic after an AKS upgrade past 1.24.3 | 1.23 to 1.24 | default_changed | kb_gap | default_changed | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H10 gke-labs: a workload no longer fits after a GKE auto-upgrade | 1.34 to 1.35 | none fits | model_gap | - | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |
| H11 ai-cfia: volumes no longer attach after the Rook 1.21 upgrade | add-on on 1.35 | default_changed | kb_gap | default_changed | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all | 0 on trigger, 0 in all |

- Labels: kb_gap 7, model_gap 4.
- Tool cells: findings on a trigger object under the trigger's category, and all findings.
- Rules fixed before the run: experiments/e1/incidents/README.md. Never pooled with Tier 1.
