# E3: block B, what became of each question inside the cluster

| Who picked | Runs | Not reported by KubePulse | No usable answer | Refused | Stopped by the checks | Worked | Undone | Kept, does not work | Not measured | Other |
|---|---|---|---|---|---|---|---|---|---|---|
| The model, where the list had an entry | 14 | 0 | 0 | 7 | 0 | 7 | 0 | 0 | 0 | 0 |
| Planted wrong picks | 15 | 0 | 0 | 0 | 0 | 0 | 15 | 0 | 0 | 0 |

- 14 of 14 live runs and 15 of 15 planted runs are there.
- Worked: the case's own check passed after KubePulse had finished, for upgrade problems after the nodes were emptied.
- A script approved every pick that the product allows to approve.
- Right changes undone by mistake: none. Undone, and not known whether right: none.
- The model was asked in 9 of these runs, in 8 of them with one change on the list. Without a usable answer: none.
- Refused: 5 by code, because the list was empty, and 2 by the model. 4 are right, and 3 are wrong, because a right change exists.
- Planted, visible and not undone exactly: none. Never applied: none.
- Seconds from the change to the undo, planted: median 14; per case c21 4, c25 582, c26 14.
- Seconds to the model's answer: median 28, longest 36. Model server, highest memory: 5354 MiB.
