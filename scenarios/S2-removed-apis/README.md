# S2: removed APIs

Spec: `docs/specs/scenarios.md` (S2). Ground truth: `scenario.yaml`.

Objects applied with API versions that Kubernetes 1.25 stops serving: `batch/v1beta1` CronJob, `policy/v1beta1` PodDisruptionBudget and `policy/v1beta1` PodSecurityPolicy. The pre-change analysis must find each one on the 1.24 cluster before the upgrade. After the cutover, the 1.25 API server must refuse the same manifests.

## How it works

- **Two clusters, both fresh for every run.** The source (`PROFILE`, `single-v1-24`) holds the objects. The target (`TARGET_PROFILE`, `single-v1-25`) is the API server after the upgrade. `cleanup.sh` deletes both.
- **Setup** applies `manifests/` (fault) or `manifests-current/` (control) to the **1.24 source** with client-side `kubectl apply`, and creates namespace `s2` on both clusters. Only the source serves the removed versions.
- **Inject and control** record the cutover: from then on, `verify.sh` checks the manifests against the 1.25 target.
- **Verify** runs a server-side dry-run (`kubectl apply --dry-run=server`) of every manifest against the serving cluster. Nothing is applied to the target except namespace `s2`. Its value is accepted files divided by files: 1 is healthy, below 0.5 is impacted.

## How to run

```bash
bash scenarios/run.sh scenarios/S2-removed-apis --check
bash scenarios/run.sh scenarios/S2-removed-apis --run-id fault-N
bash scenarios/run.sh scenarios/S2-removed-apis --control --run-id control-N
```

No dashboard token is needed: S2 runs the analyzer on the run's snapshot, with no KubePulse install in the cluster. The node images are pinned in `testbed/profiles/single-v1-24.env` and `scenario.env` (`TARGET_NODE_IMAGE`).

## Runs

| Run directory | Mode | Date | `pass` | Pre-change | Impact | Reportable | Notes |
|---|---|---|---|---|---|---|---|
| `results/scenarios/S2-removed-apis/fault-1` | fault | 2026-12-13 | false | not run | none | n/a | `setup_failed`: setup applied the 1.24 manifests to the 1.25 cluster (`no matches for kind "CronJob" in version "batch/v1beta1"`). Fixed in `setup.sh` on 2026-12-17: the target profile now loads in a subshell |
| `results/scenarios/S2-removed-apis/control-1` | control | 2026-12-13 | false | not run | none | n/a | `setup_failed`, same bug |
| `results/scenarios/S2-removed-apis/fault-2` | fault | 2026-12-23 | **true** | **3 of 3 expected findings** | 0 of 3 files accepted, 15 s after inject | yes | See below |
| `results/scenarios/S2-removed-apis/control-2` | control | 2026-12-23 | false | not run | none | no | `setup_failed` for an environment reason: kind could not start the 1.24 control plane (`kubeadm init`, wait-control-plane timed out). The Docker VM was overloaded at the time (load average about 25 on 8 CPUs, swap in use). Not an S2 defect; retried as `control-3` |
| `results/scenarios/S2-removed-apis/control-3` | control | 2026-12-23 | **true** | clean: 0 findings | 2 of 2 files accepted on 1.25 | yes | See below |

Both passing runs started on fresh clusters (`fresh_cluster: true`) and record `kb_tag: kb-v1` and git `e367f1d` with uncommitted changes. Those changes were in core's incident and runtime code and in other scenarios, none of which S2 uses. Both clusters were deleted after each run.

**fault-2.** T_inject 2026-12-23T08:04:36.689Z, T_impact 08:04:50.089Z (15 s).

- **Pre-change (RQ1):** all three expected findings, with no misses:
  - `k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed` on CronJob `s2/s2-nightly`, medium
  - `k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed` on PodDisruptionBudget `s2/s2-web`, medium
  - `k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed` on PodSecurityPolicy `s2-restricted`, high

  Each meets the ground truth's `min_severity: medium`.
- **Impact:** before the cutover, the 1.24 source accepted 3 of 3 manifests. After it, the 1.25 target accepted 0 of 3. `cronjob.yaml`, `pdb.yaml` and `psp.yaml` were each refused with `no matches for kind ... in version ...` (`verify.jsonl`).

**control-3.** The same objects at current API versions (`batch/v1` CronJob, `policy/v1` PodDisruptionBudget; no PodSecurityPolicy, and namespace `s2` labelled `pod-security.kubernetes.io/enforce=baseline`). The analyzer reported nothing (`status: clean`, 0 findings, none high or above). After the cutover, the 1.25 target accepted 2 of 2 manifests, so there was no impact.

## Known gaps

- **Runs:** 1 fault and 1 control so far; the plan is 3 + 3.
- **Baselines:** Pluto, kubent and kubepug parity (E1) is not run here. The runner's `--baselines` is a Phase 1 stub.
- **Not reproduced:** the Helm-release part of the spec (opt-in, not built), the migration of stored objects by a real upgrade, and the PodSecurityPolicy admission plugin, which kind does not enable. See `scenario.yaml`, `not_reproduced`.
- **Run data contains local paths.** `verify.jsonl` error messages include the absolute manifest path. Strip them before any run data goes into the double-blind paper.
- **Load:** cluster creation fails when the Docker VM is overloaded (see `control-2`). Run reported batches when nothing heavy runs beside them.
