# E1, added comparison: planted risks found

| Where from | Category | Planted | KubePulse | kube-upgrade-check | KubePreflight |
|---|---|---|---|---|---|
| E1's scenarios | label_removed | 1 | 1 | 0 | 0 |
| E1's scenarios | api_removed | 3 | 3 | 3 | 3 |
| E1's scenarios | readiness | 2 | 2 | 2 | 2 |
| E1's scenarios | taint_added | 1 | 1 | 0 | 0 |
| E3's upgrade problems | label_removed | 2 | 2 | 0 | 0 |
| E3's upgrade problems | taint_added | 2 | 2 | 0 | 0 |
| E3's upgrade problems | api_removed | 3 | 3 | 3 | 3 |
| E3's upgrade problems | field_removed | 4 | 4 | 1 | 0 |
| E3's upgrade problems | readiness | 4 | 4 | 4 | 4 |
| E3's upgrade problems | flag_removed | 1 | 1 | 0 | 0 |

- Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis.
- E3's problems were written so that KubePulse reports each of them: they show what the others find of KubePulse's findings, never the reverse.
- KubePreflight refuses targets below 1.25. They count as not found; see e1-added-objects.
- KubePreflight's finds for webhooks rest on WH-004 alone: a certificate that expires soon, which is a trait of our test clusters, and not the fragile backend.
