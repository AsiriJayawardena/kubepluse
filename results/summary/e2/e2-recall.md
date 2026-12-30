# E2: detection per scenario, detector and mode (fault runs)

| Scenario | Detector/mode | Detected | Recall [95% CI] | Time to detect, s: median (range) | Lead time, s: median (range) | Names the right step |
|---|---|---|---|---|---|---|
| S1 | rules/baseline | 3/3 | 1.00 [0.44, 1.00] | 134 (90 to 149) | -127 (-142 to -83) |  |
| S1 | holt-winters/baseline | 3/3 | 1.00 [0.44, 1.00] | 150 (149 to 194) | -143 (-187 to -142) |  |
| S1 | isolation-forest/baseline | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S1 | isolation-forest/cohort | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S1 | did/cohort | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S1 | mean-shift/step | 3/3 | 1.00 [0.44, 1.00] | 149 (134 to 150) | -142 (-143 to -127) | 3/3 |
| S4 | rules/baseline | 3/3 | 1.00 [0.44, 1.00] | 100 (99 to 156) | -88 (-143 to -87) |  |
| S4 | holt-winters/baseline | 3/3 | 1.00 [0.44, 1.00] | 156 (99 to 160) | -143 (-148 to -87) |  |
| S4 | isolation-forest/baseline | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S4 | isolation-forest/cohort | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S4 | did/cohort | 3/3 | 1.00 [0.44, 1.00] | 216 (159 to 220) | -203 (-208 to -147) |  |
| S4 | mean-shift/step | 0/3 | 0.00 [0.00, 0.56] |  |  | 0/0 |
| S5 | rules/baseline | 3/3 | 1.00 [0.44, 1.00] | 95 (94 to 124) | -84 (-114 to -83) |  |
| S5 | holt-winters/baseline | 3/3 | 1.00 [0.44, 1.00] | 154 (124 to 155) | -143 (-144 to -114) |  |
| S5 | isolation-forest/baseline | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S7 | rules/baseline | 3/3 | 1.00 [0.44, 1.00] | 159 (135 to 176) | -77 (-84 to -63) |  |
| S7 | holt-winters/baseline | 0/3 | 0.00 [0.00, 0.56] |  |  |  |
| S7 | isolation-forest/baseline | 0/3 | 0.00 [0.00, 0.56] |  |  |  |

- Time to detect counts from the injected fault to the moment core had scored the window.
- A negative lead time means KubePulse was later than the scenario's own probe.
