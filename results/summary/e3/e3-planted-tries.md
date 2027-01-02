# E3: every planted run, also those in which nothing was planted

| Runs | Results | Tries without the planted change |
|---|---|---|
| c21-raise_memory_limit | 5 | 0 |
| c25-restart_workload | 0 | 10 |
| c25-restart_workload-aged | 0 | 10 |
| c25-restart_workload-app-first | 5 | 0 |
| c26-previous_revision | 5 | 0 |
| c26-rollback_change | 0 | 10 |

- In a try without it, KubePulse's list did not hold the planted change, so nothing was approved and nothing was tried. No model is asked in these runs.
- Names that end in -aged and -app-first, and c26-previous_revision, come from the amendments of 2027-01-01 and 2027-01-02.
