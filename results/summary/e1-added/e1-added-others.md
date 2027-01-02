# E1, added comparison: all findings per cluster, not judged

| Input | Moment | KubePulse | kube-upgrade-check | KubePreflight |
|---|---|---|---|---|
| S1 | before | 1 critical, 8 low | 1 high, 56 info | none |
| S2 | before | 1 high, 2 medium | 3 critical, 55 info | 4 blocker, 1 info, 26 warning |
| S2-current | before | none | 1 critical, 55 info | 3 blocker, 1 info, 26 warning |
| S3 | before | 1 medium | 55 info, 1 low | 21 info, 4 warning |
| S3 | control | none | 2 critical, 55 info, 1 low | 21 info, 4 warning |
| S6 | before | 1 medium | 1 high, 55 info | 21 info, 5 warning |
| S11 | before | 6 low, 1 medium | 1 high, 56 info | none |
| S11 | control | 6 low | 10 high, 56 info | none |
| empty | before | none | 55 info | 21 info, 2 warning |
| c01 | before | 1 critical, 8 low | 1 high, 56 info | none |
| c02 | before | 1 high, 6 low | 1 high, 56 info | none |
| c03 | before | 6 low, 1 medium | 1 high, 56 info | none |
| c04 | before | 6 low, 1 medium | 1 high, 56 info | none |
| c05 | before | 1 medium | 2 critical, 55 info | 2 blocker, 2 info, 27 warning |
| c06 | before | 1 medium | 2 critical, 55 info | 3 blocker, 1 info, 27 warning |
| c07 | before | 1 medium | 52 info | 26 warning |
| c08 | before | 1 medium | 52 info | 26 warning |
| c09 | before | 1 medium | 1 high, 55 info | 21 info, 3 warning |
| c10 | before | 1 medium | 1 high, 55 info | 21 info, 3 warning |
| c11 | before | 1 medium | 55 info, 1 low | 21 info, 4 warning |
| c12 | before | 1 medium | 55 info, 1 low | 21 info, 4 warning |
| c13 | before | 1 high | 55 info | 25 warning |
| c14 | before | 1 high | 55 info | 23 warning |
| c15 | before | 1 high | 1 critical, 52 info | 25 warning |
| c16 | before | 1 medium | 3 critical, 53 info | 1 blocker, 21 info, 26 warning |

- Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis.
- Two scans of one cluster gave different rules: S1 before kube-upgrade-check, S2 before kube-upgrade-check, S2-current before kube-upgrade-check, S3 before kube-upgrade-check, S6 before kube-upgrade-check, S11 before kube-upgrade-check, empty before kube-upgrade-check, c01 before kube-upgrade-check, c02 before kube-upgrade-check, c03 before kube-upgrade-check, c04 before kube-upgrade-check, c05 before kube-upgrade-check, c06 before kube-upgrade-check, c07 before kube-upgrade-check, c08 before kube-upgrade-check, c09 before kube-upgrade-check, c10 before kube-upgrade-check, c11 before kube-upgrade-check, c12 before kube-upgrade-check, c13 before kube-upgrade-check, c14 before kube-upgrade-check, c15 before kube-upgrade-check, c16 before kube-upgrade-check.
- The reason: KubePreflight reads objects through old API versions, and kube-upgrade-check then reports that somebody still asks for them. Only the first scans are scored. They come before KubePreflight, but after our own snapshot, which causes one such finding up to 1.24. So the numbers of kube-upgrade-check for the moment 'control' are too high.
