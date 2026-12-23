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
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S5-coredns-misconfig --reuse-cluster --run-id token-fault-N
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S5-coredns-misconfig --reuse-cluster --run-id token-control-N --control
grep -rqF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/scenarios/S5-coredns-misconfig/token-fault-N && echo LEAK || echo clean
```

The fault breaks DNS for the whole cluster until `recover.sh` runs, about 11 minutes after inject (the 10-minute detection window plus grace).

## How detection is observed

- The runtime watcher (`scenarios/lib/kpruntime.py watch`) records new detections, incidents, the detector loop's results and the metrics store's state every 10 s. Detections with `probe_dns_success` are marked `expected`.
- **T_detect** is the earliest detection with `probe_dns_success` after inject: its window end, or its `evaluated_at` when it is late (scored after the metrics store came back, data-formats §5), which is likely here because the outage can cut core off from the store. **Lead time** = T_impact − T_detect.
- **KubePulse's own data path.** Since 2026-12-23 neither core nor the agents need cluster DNS to reach the bundled store:
  - core connects to the Service's ClusterIP (`checks.metrics_store.address.mode` `service`);
  - the agents' otelcol remote-writes to it, resolved at pod start by the `store-endpoint` init container through the API server (agent-protocol.md "Remote-write address"; `kubepulse_agent_remote_write_address{mode="service"}`).

  If the sidecars still cannot deliver, core takes the three probe ratios from the agents' NodeReports (data-formats §5, "NodeReport fallback"; the signal carries `source: "nodereport"`). `ground-truth.json` records the loop's results, the address mode and late detections (`evidence.metrics_path`), and how many windows had a detection (`evidence.dns_detection_coverage`), so a miss can be told apart from a blind spot.

## Runs

All runs on `kubepulse-default` (recreated 2026-12-22), with `--reuse-cluster`, so they are **not reportable**. `KUBEPULSE_DASHBOARD_TOKEN` was set from the user's token file, and each run directory was grepped for the token's first 8 characters afterwards: clean. The `-1` runs (2026-12-22) used the build before the fixes below. `token-fault-2` (2026-12-23) had the store reached by Service IP, late windows, DNS-aware incident text and pod-churn routing. `token-fault-3` and `token-control-2` also had the NodeReport fallback, restart-only trigger ranking and the single-node join to an open cluster network incident.

| Run directory | Mode | `pass` (impact) | `ground_truth` | T_detect − T_inject | Lead time | Notes |
|---|---|---|---|---|---|---|
| `results/scenarios/S5-coredns-misconfig/token-control-1` | control | true (no impact) | **pass** | none | none | Comment edit recorded as `c_fe87f97f410664e3` (`kubectl-patch`, actor `user`, category `config`, field `data.Corefile`) and on the timeline. No `probe_dns_success` detection in 600 s. Detector loop `ok` in 57/57 samples. Cleanup restored the saved Corefile |
| `results/scenarios/S5-coredns-misconfig/token-fault-1` | fault | true (10 s) | **fail** | none within 600 s (first detection 623 s, after recovery) | none | KubePulse blind during the outage: see the finding below |
| `results/scenarios/S5-coredns-misconfig/token-fault-2` | fault | true (23 s) | fail (only the expected `step_detection_aligned` miss) | 64.6 s (`rules`, window 07:40) | −42.5 s | Detected during the outage on all 3 nodes, but only windows 07:40–07:42: otelcol could not resolve the store after that. The `network` incident named DNS but chose the CoreDNS restart as trigger; a stray `unknown` incident opened on worker2 |
| `results/scenarios/S5-coredns-misconfig/token-fault-3` | fault | true (20 s) | fail (only the expected `step_detection_aligned` miss) | 69.1 s (`rules`, window 09:44) | −50.4 s | Detection in **8 of 8** windows (44 detections with NodeReport values). The `network` incident names DNS and the Corefile change as trigger. One stray `unknown` incident on worker2 remained (a race, see below) |
| `results/scenarios/S5-coredns-misconfig/token-control-2` | control | true (no impact) | **pass** | none | none | No `probe_dns_success` detection with the NodeReport fallback on; store reached by Service IP in 58/58 samples |
| `results/scenarios/S5-coredns-misconfig/token-fault-4` | fault | true (23 s) | fail (only the expected `step_detection_aligned` miss) | 64.9 s (window 10:25) | −42.7 s | With the single-node hold: exactly one incident, `network` on `cluster`, trigger the Corefile change; 8 of 8 windows (43 with NodeReport values) |
| `results/scenarios/S5-coredns-misconfig/token-fault-5` | fault | true (22 s) | fail (only the expected miss) | 74.1 s (window 12:32) | | First run with the sidecars writing by ClusterIP: no `no such host`, 3 of 49 detections with NodeReport values. Two sidecars were killed by liveness during a CPU-starved minute (Go tests were compiling beside it), leaving node_cpu gaps on those two nodes only |
| `results/scenarios/S5-coredns-misconfig/token-fault-6` | fault | true (21 s) | fail (only the expected miss) | 66.6 s (window 12:59) | −46.6 s | Final build: liveness tolerates about 2 min, init container non-root. **0** detections needed NodeReport values, no agent or sidecar restart, no `no such host`, kubelet stats continuous on every node through the outage, 8 of 8 windows, one `network` incident with the Corefile trigger |

**token-fault-1.** T_inject 2026-12-22T05:23:36.882Z, T_impact 05:23:46.288Z: the DNS ratio fell to 0.0 on every pod 10 s after the patch and restart. The check window ran until 05:33:36, and `recover.sh` restored the Corefile at 05:34:36 (`recover` event 05:34:43).

- `fault_state` and `change_recorded` pass. The fault edit is `c_512dad07539cd37a` (`kubectl-patch`, actor `user`, category `config`), and it is on the timeline.
- `dns_baseline_detection` **fails**: no detection in the window.
- `step_detection_aligned` **fails**, as expected (no rollout context).
- No incident opened in the window, so `incident_links_change` fails too (informational).

**Finding: KubePulse's runtime detection is blind while cluster DNS is down.**

- **Core lost its metrics store.** It reaches VictoriaMetrics by Service name (`collection.prometheusUrl: http://kubepulse-vm.kubepulse-system.svc:8428`). In the runtime watcher's samples during the window, `/readyz` `checks.metrics_store.ok` was true in 1 of 58, and the detector loop's `last_result` was `skipped_metrics_store` in 51 of 58 (`ground-truth.json` `evidence.metrics_path`).
- **The agents buffered, so the data arrived late.** The agents' otelcol also remote-writes by Service name and queued on disk. After recovery the store holds the whole outage: `probe_dns_success` 0.00 on all three nodes for 05:25 to 05:34 (read through `GET /api/v1/series` at 05:35:46).
- **The skipped windows were never scored.** The first detections came only after DNS was back: `rules` (`probe_dns_success`, risk 1.0) on all three nodes at window 05:34:00, and again at 05:35:00 (risk 0.8).

**Root-cause questions, answered with evidence** (investigated 2026-12-22 after the run, read-only: the run directory, the API, core's SQLite opened with `mode=ro`, and core's log):

| Question | Answer |
|---|---|
| Did `probe_dns_success` drop? | Yes, fully: 0.00 on all three nodes for 05:25 to 05:34 (`GET /series`). The canary's `kubepulse_probe_failures_total{probe="dns",reason="dns"}` (NXDOMAIN) went from 0 before inject (`artifacts/pre/agent-probes-*.txt`) to 3 to 5 per node about a minute after it (`artifacts/post/`) |
| Did the probe resolve through the broken CoreDNS, or use a cached answer or a name that still resolves? | Through it. The name, `kubernetes.default.svc.cluster.local`, is in the zone the fault moved, and the canary uses the cluster resolver. The `dns` failure reason is a resolver answer, not a timeout, and the ratio is 0, so nothing was cached |
| Did rules, Holt-Winters, step or cohort see it? | Not during the outage. From 05:23:45, 8 s after inject, core logs `feature <name>/node: query failed (unavailable)` for every feature. `/readyz` `checks.metrics_store.ok` turned false at 05:23:55, the windows of 05:23:42 and 05:24:42 ran with every feature `unavailable`, and every window from 05:25 was `skipped_metrics_store` (`artifacts/runtime-watch/samples.jsonl`). The `detections` table holds 6 rows between 05:15 and 05:45, all `rules` with `probe_dns_success`: risk 1.0 at window 05:34:00 (created 05:34:56) and 0.8 at 05:35:00 (created 05:35:42), both after recovery. Holt-Winters and isolation-forest raised nothing, even in those two windows (not investigated further). Step and cohort modes need a rollout context, and there was none |
| Was there enough history? | Yes. Core had scored about 60 windows since its restart at 04:24, the store held about 11 h, and `rules` needs none |
| Did the `bad_direction` change or the window mean make the drop too shallow? | No. The feature was 0.0 (every round failed) against the rule's 0.5, and the 05:35 window read 0.25 only because DNS was back halfway through it |

**token-fault-2 and token-fault-3 (2026-12-23).**

- **Detection during the outage.** In `token-fault-2`, `rules` flagged `probe_dns_success` on all three nodes in the 07:40 window, 65 s after inject. The store answered every query through the Service IP (57 of 57 samples). But detections stopped after 07:42 although the ratio stayed 0.00 until recovery. The agents' otelcol logged `lookup kubepulse-vm.kubepulse-system.svc on 10.96.0.10:53: no such host`, so the store held no fresh probe samples and the windows scored empty. With the NodeReport fallback, `token-fault-3` had a detection in 8 of 8 windows (`dns_detection_continues`). From the second window on, the values came from the agents' NodeReports.
- **The trigger.** The injection patches the Corefile and then restarts CoreDNS 1 s later. In `token-fault-2` the nearer record, the restart (`spec.template.metadata.annotations[kubectl.kubernetes.io/restartedAt]`), was chosen. Restart-only records now rank after content changes of the same tier, and `token-fault-3`'s incident names the Corefile change (`incident_dns_trigger` passes).
- **The stray node incident.** In both runs one node's first detection came a window before the others', while no cluster network incident was open. It opened an `unknown` incident on that node. The fix after `token-fault-3`: a single node's probe detections hold for `openAfterSeconds` before opening, so the others can join the cluster incident, and if they do open alone the type is `network` on the node (data-formats §9 Grouping). Not yet rerun.
- **Agents.** No agent or canary restarted during `token-fault-3`'s outage.

**token-fault-4 to token-fault-6 (2026-12-23, after the last fixes).** The single-node hold left exactly one incident (`token-fault-4`). With the sidecars writing to the store's ClusterIP, the DNS outage no longer stops them. In `token-fault-6` every probe sample reached the store on time: 0 NodeReport fills, against 43 in `token-fault-4`. The `node_cpu` series from kubelet stats also has every minute on every node from inject to recovery.

**Second finding (token-fault-1, fixed 2026-12-23): the late incident names an unrelated trigger.** The one incident (`i_c00a8103edc29599`, `network` on `cluster`, `critical`) opened at 05:34:57, after recovery, and resolved at 05:47:12. Its likely cause reads: "Pod network problem: cross-node probes dropped on ... Likely trigger: change c_55c5520891b04e1c at 2026-12-22T05:07:28Z by an unknown manager (deleted)".

- **That change is unrelated.** It is the deletion of Service `s8/s8-web` by S8's cleanup, 16 minutes before the DNS fault.
- **The real trigger is excluded by the spec.** The Corefile change (`c_512dad07539cd37a`, `/ConfigMap/kube-system/coredns`, category `config`) cannot be linked, because the `network` row accepts only category `network` changes within `changeLookbackMinutes` (data-formats §9, "Likely trigger change").
- **The text is too generic.** It says "cross-node probes dropped", while the probe that dropped was DNS; every `probe_*` detection becomes a `NetworkProbeDrop`.

Both behaviours follow the spec as written, so they are spec gaps (a DNS-config change, or a DNS-specific row, for probe-DNS drops), not code defects. Reported, not fixed.

So a cluster-wide DNS failure is detected only after it is fixed, and the incident that follows blames an unrelated change. Possible directions, for the core and platform owners: reach the store by ClusterIP or a resolved address, re-score skipped windows once their data arrives, or use the agents' NodeReport probe ratios, which travel through the API server, as a fallback signal. **Not fixed here (core is out of scope).**

**Since this run (2026-12-23, not yet re-run on kind).** Both findings are addressed in core; the next fault run checks them:

- **Store reachability:** core now reaches a store URL that names a Service (`<name>.<namespace>.svc`) by the Service's ClusterIP from its informer cache, so cluster DNS is not on the path. Other hosts use a cached DNS answer for up to `collection.storeAddress.maxStaleMinutes`. `/readyz` reports `checks.metrics_store.address.mode` (`service` expected here).
- **Late windows:** windows skipped while the store was unreachable are kept (`intelligence.runtime.backfill`) and scored in order once it answers. Their detections keep the window's `ts` and carry `late: true` and `evaluated_at`; T_detect uses `evaluated_at` for them (data-formats §5).
- **Incident text and trigger:** the `network` likely cause now names the probe kinds ("DNS probes failed on …"), and a DNS-only drop ranks the cluster DNS components first as likely trigger (data-formats §9, "Network causes"), so the Corefile change can be the trigger and an unrelated Service deletion is evidence only.
- **Not built:** the NodeReport fallback signal.

A fault run must check:

1. `pass` (impact): the DNS ratio is below 0.5 within 240 s.
2. `fault_state`: the Corefile has `kubernetes cluster.local.invalid`.
3. `dns_baseline_detection`: a baseline detection with `probe_dns_success` within 600 s; which detector, which nodes, T_detect.
4. `step_detection_aligned`: expected to fail (see above).
5. `change_recorded`: the change record of `kube-system/coredns` and its timeline item.
6. Informational: a detection on every node (`dns_detection_every_node`); a detection in every window until the check window ends (`dns_detection_continues`); an incident links the Corefile change (`incident_links_change`); its likely cause says "DNS probes failed" and names the Corefile change as trigger (`incident_dns_trigger`). Before 2026-12-23 neither link was possible (see the second finding).
7. `evidence.metrics_path`: whether the detector loop scored during the fault, `checks.metrics_store.address.mode`, and whether detections were late.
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
