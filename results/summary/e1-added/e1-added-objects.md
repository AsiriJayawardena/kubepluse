# E1, added comparison: every planted object

| Input | Category | Object | Target | KubePulse | kube-upgrade-check | KubePreflight |
|---|---|---|---|---|---|---|
| S1 | label_removed | BGPPeer peer-with-route-reflectors | 1.24 | found | rule only | refused (with its lowest target: rule only) |
| S2 | api_removed | CronJob s2/s2-nightly | 1.25 | found | found: dep-batch-cronjob | found: API-001 |
| S2 | api_removed | PodDisruptionBudget s2/s2-web | 1.25 | found | found: dep-policy-poddisruptionbudget | found: API-001 |
| S2 | api_removed | PodSecurityPolicy s2-restricted | 1.25 | found | found: dep-policy-podsecuritypolicy | found: API-001 |
| S3 | readiness | ValidatingWebhookConfiguration s3-fail-closed | 1.32 | found | found: preflight-webhook-fail-policy | found: WH-004 |
| S6 | readiness | PodDisruptionBudget s6/s6-critical | 1.32 | found | found: preflight-pdb-blocks-drain | found: PDB-001 |
| S11 | taint_added | DaemonSet s11/s11-agent | 1.24 | found | rule only | refused (with its lowest target: found: NODE-003) |
| c01 | label_removed | BGPPeer zone-a-uplink | 1.24 | found | rule only | refused (with its lowest target: rule only) |
| c02 | label_removed | DaemonSet platform-backup/etcd-size-report | 1.24 | found | rule only | refused (with its lowest target: found: NODE-003) |
| c03 | taint_added | DaemonSet observability/node-metrics | 1.24 | found | rule only | refused (with its lowest target: found: NODE-003) |
| c04 | taint_added | Deployment platform-certs/cert-dates | 1.24 | found | rule only | refused (with its lowest target: found: NODE-003) |
| c05 | api_removed | HorizontalPodAutoscaler checkout/payment-api | 1.25 | found | found: dep-autoscaling-hpa-v2beta1 | found: API-001 |
| c06 | api_removed | RuntimeClass isolated | 1.25 | found | found: dep-node-runtimeclass | found: API-001 |
| c07 | field_removed | Deployment documents/statement-renderer | 1.27 | found | missed | rule only |
| c08 | field_removed | DaemonSet hardware/disk-inspector | 1.27 | found | missed | rule only |
| c09 | readiness | PodDisruptionBudget billing/invoice-portal | 1.32 | found | found: preflight-pdb-blocks-drain | found: PDB-001 |
| c10 | readiness | PodDisruptionBudget logistics/dispatch-bus | 1.32 | found | found: preflight-pdb-blocks-drain | found: PDB-001 |
| c11 | readiness | MutatingWebhookConfiguration cost-tagger | 1.32 | found | found: preflight-webhook-fail-policy | found: WH-004 |
| c12 | readiness | ValidatingWebhookConfiguration image-policy | 1.32 | found | found: preflight-webhook-fail-policy | found: WH-004 |
| c13 | field_removed | CronJob publishing/catalogue-export | 1.31 | found | rule only | rule only |
| c14 | flag_removed | Node *worker2 | 1.31 | found | rule only | rule only |
| c15 | field_removed | PersistentVolume ledger-archive | 1.27 | found | found: plugin-removed-awsElasticBlockStore | rule only |
| c16 | api_removed | HorizontalPodAutoscaler search/product-search | 1.26 | found | found: dep-autoscaling-hpa-v2beta2 | found: API-001 |

- Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis.
- After 'found': the rules that name the object.
