# E1, added comparison: objects without the risk ('found' is a false alarm)

| Input | Category | Object | Target | KubePulse | kube-upgrade-check | KubePreflight |
|---|---|---|---|---|---|---|
| S2-current | api_removed | CronJob s2/s2-nightly | 1.25 | missed | rule only | found: API-001 |
| S2-current | api_removed | PodDisruptionBudget s2/s2-web | 1.25 | missed | rule only | found: API-001 |
| S2-current | api_removed | PodSecurityPolicy s2-restricted | 1.25 | missed | rule only | rule only |
| S3 | readiness | ValidatingWebhookConfiguration s3-fail-closed | 1.32 | missed | found: preflight-webhook-fail-policy | found: WH-004 |
| S11 | taint_added | DaemonSet s11/s11-agent | 1.24 | missed | rule only | refused (with its lowest target: found: NODE-003) |

- Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis.
