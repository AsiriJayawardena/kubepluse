# E1: determinism, two fresh processes per input

| Tool | Inputs | Equal | Different | Different on |
|---|---|---|---|---|
| KubePulse | 28 | 28 | 0 | - |
| Pluto | 28 | 28 | 0 | - |
| kubent | 28 | 28 | 0 | - |
| kubepug | 28 | 28 | 0 | - |

- KubePulse: sha256 of the sorted findings without created_at, PYTHONHASHSEED 1 and 2 (PREREG E1 D1). Baselines: sha256 of the sorted unit keys.
- Cost repetitions with differing findings hashes: 0 of 34 groups.
