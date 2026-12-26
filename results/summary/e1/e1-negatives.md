# E1: false positives on negative conditions (the scenario's risk is absent)

| Category | KubePulse | Pluto | kubent | kubepug |
|---|---|---|---|---|
| api_removed | 0 | 0 | 0 | 0 |
| label_removed | 0 | 0 | 0 | 0 |
| taint_added | 0 | 0 | 0 | 0 |
| flag_removed | 0 | 0 | 0 | 0 |
| node_requirement | 0 | 0 | 0 | 0 |
| field_removed | 0 | 0 | 0 | 0 |
| default_changed | 0 | 0 | 0 | 0 |
| config_value | 0 | 0 | 0 | 0 |
| component_version | 0 | 0 | 0 | 0 |
| readiness | 0 | 0 | 0 | 0 |

- Negative conditions: S11-control-plane-taint/post-tolerated, S2-removed-apis/manifests-current-apis, S2-removed-apis/pre-current-apis, S3-webhook-fail-closed/post-two-backends
