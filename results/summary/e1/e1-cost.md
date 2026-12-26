# E1: analyzer cost, median [IQR] over repetitions

| Series | Input | Objects | Target | OK runs | Analyze s | Process wall s | Peak RSS MiB | Same findings |
|---|---|---|---|---|---|---|---|---|
| real | S2-removed-apis/control-3/snapshot-pre | 274 | 1.25 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S2-removed-apis/fault-2/snapshot-pre | 275 | 1.25 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S11-control-plane-taint/control-2/snapshot-post | 285 | 1.24 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 35 [35, 36] | yes |
| real | S11-control-plane-taint/control-2/snapshot-pre | 285 | 1.24 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S11-control-plane-taint/control-1/snapshot-post | 286 | 1.24 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S11-control-plane-taint/control-1/snapshot-pre | 286 | 1.24 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S11-control-plane-taint/fault-1/snapshot-pre | 286 | 1.24 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S11-control-plane-taint/fault-2/snapshot-pre | 286 | 1.24 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S6-pdb-blocks-drain/control-1/snapshot-pre | 286 | 1.32 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S6-pdb-blocks-drain/control-2/snapshot-pre | 286 | 1.32 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S6-pdb-blocks-drain/fault-1/snapshot-pre | 286 | 1.32 | 5/5 | 0.24 [0.23, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S6-pdb-blocks-drain/fault-2/snapshot-pre | 286 | 1.32 | 5/5 | 0.23 [0.23, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S3-webhook-fail-closed/control-1/snapshot-pre | 292 | 1.32 | 5/5 | 0.23 [0.23, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S3-webhook-fail-closed/control-2/snapshot-pre | 292 | 1.32 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S3-webhook-fail-closed/fault-1/snapshot-pre | 292 | 1.32 | 5/5 | 0.24 [0.23, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S3-webhook-fail-closed/fault-2/snapshot-pre | 292 | 1.32 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S3-webhook-fail-closed/control-1/snapshot-post | 293 | 1.32 | 5/5 | 0.24 [0.24, 0.24] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S9-removed-kubelet-flag/fault-2/snapshot-pre | 369 | 1.34 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 37 [37, 37] | yes |
| real | S9-removed-kubelet-flag/control-1/snapshot-pre | 370 | 1.34 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 37 [37, 37] | yes |
| real | S13-cgroup-v1/control-1/snapshot-pre | 375 | 1.35 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 37 [37, 37] | yes |
| real | S13-cgroup-v1/fault-ignorepreflight-1/snapshot-pre | 375 | 1.35 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 37 [37, 37] | yes |
| real | S1-reddit-rr/20261212T134325Z-fault/snapshot-pre | 392 | 1.24 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S1-reddit-rr/20261212T123448Z-fault/snapshot-pre | 393 | 1.24 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S1-reddit-rr/20261212T124808Z-control/snapshot-pre | 393 | 1.24 | 5/5 | 0.25 [0.24, 0.25] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S1-reddit-rr/20261212T135345Z-control/snapshot-pre | 393 | 1.24 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 36 [36, 36] | yes |
| real | S10-clean-upgrade/control-1/snapshot-pre | 412 | 1.35 | 5/5 | 0.25 [0.25, 0.25] | 0.41 [0.41, 0.41] | 38 [38, 38] | yes |
| synthetic | - | 1000 | 1.25 | 5/5 | 0.28 [0.28, 0.28] | 0.47 [0.47, 0.47] | 40 [40, 41] | yes |
| synthetic | - | 1000 | 1.38 | 5/5 | 0.35 [0.35, 0.35] | 0.52 [0.52, 0.52] | 41 [41, 41] | yes |
| synthetic | - | 5000 | 1.25 | 5/5 | 0.51 [0.51, 0.51] | 0.67 [0.67, 0.67] | 87 [87, 87] | yes |
| synthetic | - | 5000 | 1.38 | 5/5 | 0.86 [0.86, 0.87] | 1.02 [1.02, 1.02] | 87 [87, 87] | yes |
| synthetic | - | 20000 | 1.25 | 5/5 | 1.76 [1.76, 1.78] | 1.92 [1.92, 1.97] | 270 [270, 270] | yes |
| synthetic | - | 20000 | 1.38 | 5/5 | 3.28 [3.26, 3.31] | 3.47 [3.42, 3.47] | 270 [270, 270] | yes |
| synthetic | - | 50000 | 1.25 | 5/5 | 4.77 [4.76, 4.80] | 4.93 [4.92, 4.97] | 571 [571, 571] | yes |
| synthetic | - | 50000 | 1.38 | 5/5 | 9.00 [8.91, 9.00] | 9.19 [9.09, 9.19] | 571 [570, 571] | yes |

- Analyze s: kubepulse.cli.main in-process (load, analyse, write); process wall s adds interpreter start and uv run. Warm-up repetition 0 is excluded (PREREG E1 C2).
- Platform: {'machine': 'x86_64', 'python': '3.12.13', 'release': '6.8.0-1077-azure', 'system': 'Linux'}
