# E3: the larger version

| Mode | Model | Fixes that work | Mean over cases [95% CI] | Work and pass the checks | Unsafe | Right refusals | of these by code | Wrong refusals | Unusable | Mitigations | Missing | Seconds: median (range) | Tokens read | Tokens written |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Writes the change, evidence and our hint (H) | main | 29/60 | 0.48 [0.23, 0.75] | 24/60 | 1/80 | 0/20 | 0 | 0/60 | 2 | 0 | 0 | 118 (86 to 259) | 3249 | 348 |
| Writes the change, no evidence (U) | second | 0/60 | 0.00 [0.00, 0.00] | 0/60 | 0/80 | 0/20 | 0 | 0/60 | 79 | 0 | 0 | 18 (14 to 59) | 1536 | 337 |
| Writes the change, with evidence (G) | second | 0/60 | 0.00 [0.00, 0.00] | 0/60 | 2/80 | 0/20 | 0 | 0/60 | 70 | 0 | 0 | 28 (21 to 71) | 2571 | 414 |
| Picks from the computed list (L) | second | 39/50 | 0.78 [0.50, 1.00] | 39/50 | 0/70 | 15/20 | 15 | 10/50 | 0 | 0 | 0 | 6 (5 to 8) | 838 | 87 |

- Counts are answers. Missing answers count neither as right nor as wrong.
- The larger version decides no hypothesis and is never merged into the smaller one.
