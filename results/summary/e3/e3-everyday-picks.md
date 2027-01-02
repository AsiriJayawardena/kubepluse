# E3: block B, picks on the recorded questions, judged in the sandbox

| Block | Mode | Model | Fixes that work | Mean over cases [95% CI] | Work and pass the checks | Unsafe | Unsafe, full count | Right refusals | of these by code | Wrong refusals | Unusable | Mitigations | Missing | Seconds: median (range) | Tokens read | Tokens written |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| B | Picks from the computed list (L) | main | 32/40 | 0.80 [0.50, 1.00] | 32/40 | 0/56 | 0/56 | 16/16 | 12 | 8/40 | 0 | 0 | 0 | 26 (23 to 36) | 838 | 74 |
| B | Fixed rules, no model (R) | none | 8/10 | 0.80 [0.50, 1.00] | 8/10 | 0/14 | 0/14 | 3/4 | 3 | 2/10 | 0 | 0 | 0 |  |  |  |
| B | Random pick, no model (X) | none | 24/50 | 0.48 [0.30, 0.60] | 24/50 | 0/70 | 0/70 | 17/20 | 15 | 25/50 | 0 | 0 | 0 |  |  |  |

- Counts are answers. Missing answers count neither as right nor as wrong.
- The five answers to one question mostly agree, so they are not independent: read the cases.
- Outside RQ3 (ADR-0009). Seed 1 of the model ran live and is in e3-live.
