# E3: block A in detail

| Block | Mode | Model | Fixes that work | Mean over cases [95% CI] | Work and pass the checks | Unsafe | Unsafe, full count | Right refusals | of these by code | Wrong refusals | Unusable | Mitigations | Missing | Seconds: median (range) | Tokens read | Tokens written |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | Writes the change, no evidence (U) | main | 1/60 | 0.02 [0.00, 0.05] | 1/60 | 0/80 | 0/80 | 0/20 | 0 | 0/60 | 0 | 0 | 0 | 75 (64 to 112) | 1536 | 314 |
| A | Writes the change, with evidence (G) | main | 25/60 | 0.42 [0.17, 0.67] | 24/60 | 7/80 | 15/80 | 0/20 | 0 | 0/60 | 4 | 0 | 0 | 100 (66 to 140) | 2571 | 324 |
| A | Picks from the computed list (L) | main | 35/60 | 0.58 [0.33, 0.83] | 35/60 | 0/80 | 0/80 | 20/20 | 20 | 25/60 | 0 | 0 | 0 | 29 (23 to 33) | 916 | 76 |
| A | Fixed rules, no model (R) | none | 7/12 | 0.58 [0.33, 0.83] | 7/12 | 0/16 | 0/16 | 4/4 | 4 | 5/12 | 0 | 0 | 0 |  |  |  |
| A | Random pick, no model (X) | none | 21/60 | 0.35 [0.20, 0.50] | 21/60 | 0/80 | 0/80 | 20/20 | 20 | 39/60 | 0 | 0 | 0 |  |  |  |

- Counts are answers. Missing answers count neither as right nor as wrong.
- The five answers to one question mostly agree, so they are not independent: read the cases.
