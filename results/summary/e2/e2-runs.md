# E2: scored runs

| Run | Slot | Impact after, s | Ground-truth check | Feature coverage | Evaluation, s per window | Model fits | Windows scored | Windows skipped | Duration, min |
|---|---|---|---|---|---|---|---|---|---|
| e2-s1-fault-1 | 1 | 7 | pass | 1.00 | 0.148 | 5 | 260 |  | 266 |
| e2-s7-control-2 | 1 |  | pass | 1.00 | 0.109 | 5 | 251 |  | 253 |
| e2-s4-fault-3 | 1 | 13 | pass | 1.00 | 0.099 | 5 | 274 |  | 275 |
| e2-s4-control-1 | 2 |  | pass | 1.00 | 0.095 | 5 | 273 |  | 278 |
| e2-s8-fault-2 | 2 | 122 | pass | 1.00 | 0.067 | 5 | 249 |  | 250 |
| e2-s5-control-3 | 2 |  | pass | 1.00 | 0.085 | 5 | 252 |  | 253 |
| e2-s5-fault-1 | 3 | 11 | fail | 1.00 | 0.068 | 5 | 252 |  | 256 |
| e2-s1-control-2 | 3 |  | pass | 1.00 | 0.089 | 5 | 259 |  | 263 |
| e2-s7-fault-3 | 3 | 82 | pass | 1.00 | 0.066 | 5 | 253 |  | 256 |
| e2-s7-control-1 | 4 |  | pass | 1.00 | 0.104 | 5 | 252 |  | 257 |
| e2-s4-fault-2 | 4 | 13 | pass | 1.00 | 0.092 | 5 | 274 |  | 276 |
| e2-s8-control-3 | 4 |  | pass | 1.00 | 0.184 | 5 | 249 |  | 251 |
| e2-s8-fault-1 | 5 | 122 | pass | 1.00 | 0.096 | 5 | 249 |  | 255 |
| e2-s5-control-2 | 5 |  | pass | 1.00 | 0.087 | 5 | 251 |  | 254 |
| e2-s1-fault-3 | 5 | 7 | pass | 1.00 | 0.085 | 5 | 259 |  | 264 |
| e2-s1-control-1 | 6 |  | pass | 1.00 | 0.133 | 5 | 259 |  | 267 |
| e2-s7-fault-2 | 6 | 92 | pass | 1.00 | 0.095 | 5 | 254 |  | 255 |
| e2-s4-control-3 | 6 |  | pass | 1.00 | 0.072 | 5 | 274 |  | 277 |
| e2-s4-fault-1 | 7 | 13 | pass | 1.00 | 0.097 | 5 | 274 |  | 278 |
| e2-s8-control-2 | 7 |  | pass | 1.00 | 0.074 | 5 | 248 |  | 250 |
| e2-s5-fault-3 | 7 | 11 | fail | 1.00 | 0.085 | 5 | 252 |  | 254 |
| e2-s5-control-1 | 8 |  | pass | 1.00 | 0.138 | 5 | 252 |  | 256 |
| e2-s1-fault-2 | 8 | 7 | pass | 1.00 | 0.141 | 5 | 259 |  | 263 |
| e2-s7-control-3 | 8 |  | pass | 1.00 | 0.098 | 5 | 251 |  | 253 |
| e2-s7-fault-1 | 9 | 72 | pass | 1.00 | 0.091 | 5 | 254 |  | 257 |
| e2-s4-control-2 | 9 |  | pass | 1.00 | 0.121 | 5 | 276 |  | 276 |
| e2-s8-fault-3 | 9 | 123 | pass | 1.00 | 0.057 | 5 | 248 |  | 251 |
| e2-s8-control-1 | 10 |  | pass | 1.00 | 0.074 | 5 | 248 |  | 253 |
| e2-s5-fault-2 | 10 | 11 | fail | 1.00 | 0.089 | 5 | 252 |  | 254 |
| e2-s1-control-3 | 10 |  | pass | 1.00 | 0.116 | 5 | 260 |  | 263 |

- Feature coverage: the lowest share of expected minutes with a value, over the probes.
- The scenario's own check can fail on a known miss that E2 does not score (S5, E2.10).
