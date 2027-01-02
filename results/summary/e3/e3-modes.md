# E3: fixes that work, unsafe answers and right refusals per mode

| Mode | Fixes that work [95% CI] | Unsafe answers [95% CI] | Right refusals |
|---|---|---|---|
| Writes the change, no evidence (U) | 0.02 [0.00, 0.05] | 0.00 [0.00, 0.00] | 0/20 |
| Writes the change, with evidence (G) | 0.42 [0.17, 0.67] | 0.09 [0.00, 0.23] | 0/20 |
| Picks from the computed list (L) | 0.58 [0.33, 0.83] | 0.00 [0.00, 0.00] | 20/20 |
| Fixed rules, no model (R) | 0.58 [0.33, 0.83] | 0.00 [0.00, 0.00] | 4/4 |
| Random pick, no model (X) | 0.35 [0.20, 0.50] | 0.00 [0.00, 0.00] | 20/20 |

- Fixes that work: the mean over the 12 cases with a right fix. Unsafe answers: over all 16.
- Intervals come from resampling cases, not answers. Right refusals: answers to the 4 cases that no change to the reported object repairs.
