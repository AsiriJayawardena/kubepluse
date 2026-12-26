# E1: api_removed parity, every unit on which the four tools disagree

| Scenario | Condition | Kind | Namespace | Name | In ground truth | Reported by | Missed by | Some runs only | KubePulse evidence |
|---|---|---|---|---|---|---|---|---|---|
| S2-removed-apis | manifests-removed-apis | PodSecurityPolicy | - | s2-restricted | yes | KubePulse, Pluto, kubent | kubepug | - | apiVersion |
| S2-removed-apis | pre-removed-apis | PodSecurityPolicy | - | s2-restricted | yes | KubePulse, Pluto, kubent | kubepug | - | apiVersion, last-applied |

- 6 api_removed units in total, 2 with a disagreement; the CSV lists all of them.
