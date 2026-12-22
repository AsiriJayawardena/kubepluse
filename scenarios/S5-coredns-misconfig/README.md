# S5: CoreDNS misconfiguration

Spec: `docs/specs/scenarios.md` (S5). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`. Phase 2 (runtime detectors, RQ2).

## What it reproduces

The Corefile in `kube-system/coredns` is edited so that the `kubernetes` plugin serves `cluster.local.invalid` instead of `cluster.local`, and CoreDNS is restarted. Every in-cluster Service name then goes down the plugin chain to `forward . /etc/resolv.conf` and comes back NXDOMAIN. Every pod's lookups of `kubernetes.default.svc.cluster.local` fail, including the KubePulse canary's DNS probe on every node.

Ground truth (`scenario.yaml`):

- **Baseline:** a baseline-mode detection with `probe_dns_success`.
- **Step:** the spec also asks for a step-mode detection aligned with the ConfigMap change. That item is **expected to miss**: step mode runs only with a rollout context, and its change points are rollout steps (data-formats §5), while S5 has no rollout. It is kept and reported, not removed.
- **Change record:** the Corefile edit is a change record and a timeline item.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh`; checks KubePulse and the metrics store; saves the pristine Corefile to `.cache/kind/<cluster>/scenarios/s5-corefile.orig`, refusing to continue if it is not the expected kubeadm one. If an interrupted run left the Corefile changed, it restores the saved one first. Then it deploys `s5-probe` (one idle busybox pod per node) and waits for verify healthy |
| `inject.sh` | `kubectl patch configmap coredns` (the zone replaced, built from the saved copy), then `kubectl rollout restart deployment/coredns` |
| `control.sh` | The same patch and restart, with a comment line (`# kubepulse S5 control <ts>`) above the server block |
| `verify.sh` | Every `s5-probe` pod runs `nslookup kubernetes.default.svc.cluster.local` 3 times through `kubectl exec` (the API server and kubelet do not use cluster DNS). Success ratio: healthy at or above 0.9, impacted below 0.5 |
| `collect.sh DIR` | The Corefile, CoreDNS and probe pods, kube-system Events, the agents' DNS probe metrics and core metrics. Before the action it starts the runtime watcher; after the window it runs `kpruntime.py check --scenario S5` |
| `recover.sh` | Fault runs: restores the saved Corefile, restarts CoreDNS, waits for verify healthy (`recover` event) |
| `cleanup.sh` | Restores the saved Corefile when it differs (fault or control), restarts CoreDNS, deletes namespace `s5` and the saved copy. Idempotent |
| `lib-s5.sh` | The Corefile transforms (pure) and the restore, through the `kc` function its callers pass in |

## How to run

```bash
bash scenarios/run.sh scenarios/S5-coredns-misconfig --check
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S5-coredns-misconfig --reuse-cluster --run-id token-fault-1
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S5-coredns-misconfig --reuse-cluster --run-id token-control-1 --control
grep -rqF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/scenarios/S5-coredns-misconfig/token-fault-1 && echo LEAK || echo clean
```

The fault breaks DNS for the whole cluster until `recover.sh` runs, about 11 minutes after inject (the 10-minute detection window plus grace).

## How detection is observed

- The runtime watcher (`scenarios/lib/kpruntime.py watch`) records new detections, incidents, the detector loop's results and the metrics store's state every 10 s. Detections with `probe_dns_success` are marked `expected`.
- **T_detect** is the earliest detection with `probe_dns_success` after inject (window end). **Lead time** = T_impact − T_detect.
- **KubePulse's own data path uses cluster DNS.** Core reaches VictoriaMetrics, and the agents' otelcol remote-writes to it, by Service name. During the fault the detector loop may skip windows (`skipped_metrics_store`), and samples reach the store late from otelcol's on-disk queue, after their windows were scored. `ground-truth.json` records the loop's results during the window (`evidence.metrics_path`), so a miss can be told apart from a blind spot.

## Runs

Filled in from the run directories below.

| Run directory | Mode | `pass` (impact) | `ground_truth` | T_detect − T_inject | Lead time | Notes |
|---|---|---|---|---|---|---|

A fault run must check:

1. `pass` (impact): the DNS ratio is below 0.5 within 240 s.
2. `fault_state`: the Corefile has `kubernetes cluster.local.invalid`.
3. `dns_baseline_detection`: a baseline detection with `probe_dns_success` within 600 s; which detector, which nodes, T_detect.
4. `step_detection_aligned`: expected to fail (see above).
5. `change_recorded`: the change record of `kube-system/coredns` and its timeline item.
6. Informational: a detection on every node, and whether an incident links the Corefile change. A ConfigMap change is category `config`, and a `cluster` network incident links only `network` changes, so no link is expected.
7. `evidence.metrics_path`: whether the detector loop scored during the fault.
8. Recovery: `recover` event, and the Corefile equals the saved one after cleanup.
9. Leak check clean.

A control run must check: no impact, `no_dns_detection`, `change_recorded`, the Corefile restored by cleanup, and a clean leak check.

## Deviations from reality and known gaps

- **Direct fault**, not an upgrade step. kubeadm migrates the CoreDNS ConfigMap during `kubeadm upgrade apply`; that path is not exercised.
- **All or nothing.** Every cluster lookup fails at once; partial failures (one bad replica, a slow upstream) are not covered.
- **Step mode cannot align with a ConfigMap change** in the current design: change points are rollout steps only. The spec's ground truth asks for it, and the miss is reported.
- **The restart leaves its mark:** `kubectl rollout restart` leaves the `kubectl.kubernetes.io/restartedAt` annotation on the CoreDNS pod template; nothing else stays changed.
- **Not reportable yet.** The runs reuse `kubepulse-default` (`--reuse-cluster`). The 3 + 3 runs on fresh clusters are not done.

## Offline checks (2026-12-21)

- `run.sh --check` passes, and shellcheck 0.10.0 (`-x -s bash -S warning`) is clean.
- The `nslookup` parsing ran in a throwaway container of the pinned busybox image: NXDOMAIN counts 0, an answer counts 1.
