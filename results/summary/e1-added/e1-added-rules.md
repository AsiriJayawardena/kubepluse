# E1, added comparison: the rule lists, in both directions

| What | Compared with | KubePulse | The other | In both | Only KubePulse | Only the other |
|---|---|---|---|---|---|---|
| API versions that are no longer served | kube-upgrade-check | 33 | 38 | 28 | 5 | 10 |
| API versions that are no longer served | KubePreflight | 33 | 15 | 15 | 18 | 0 |
| Component flags that are removed | kube-upgrade-check | 103 | 42 | 41 | 62 | 1 |
| Feature gates that can no longer be set | kube-upgrade-check | 0 patterns | 213 | 0 |  | 213 |
| Volume plugins that are removed | kube-upgrade-check | 13 | 14 | 13 | 0 | 1 |

- Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis.
- Changes that take effect in 1.25 to 1.37. What a rule says and how well it detects is not compared.
