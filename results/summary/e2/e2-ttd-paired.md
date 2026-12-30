# E2: time to detect against the static rules in the same run

| Run | Detector/mode | Minus rules, s |
|---|---|---|
| e2-s1-fault-1 | holt-winters/baseline | +60 |
| e2-s1-fault-1 | mean-shift/step | +60 |
| e2-s1-fault-3 | holt-winters/baseline | +0 |
| e2-s1-fault-3 | mean-shift/step | +0 |
| e2-s1-fault-2 | holt-winters/baseline | +60 |
| e2-s1-fault-2 | mean-shift/step | +0 |
| e2-s4-fault-3 | holt-winters/baseline | +60 |
| e2-s4-fault-3 | did/cohort | +120 |
| e2-s4-fault-2 | holt-winters/baseline | +0 |
| e2-s4-fault-2 | did/cohort | +60 |
| e2-s4-fault-1 | holt-winters/baseline | +0 |
| e2-s4-fault-1 | did/cohort | +60 |
| e2-s5-fault-1 | holt-winters/baseline | +60 |
| e2-s5-fault-3 | holt-winters/baseline | +0 |
| e2-s5-fault-2 | holt-winters/baseline | +60 |

- Positive: slower than the rules. Only runs in which both detected (PREREG E2.8).
