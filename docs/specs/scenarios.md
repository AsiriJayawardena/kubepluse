# Spec: fault scenarios S1–S15

The directory contract and runner are defined in the `fault-scenario` skill. This file defines **what** each scenario reproduces and its ground truth. Tiers are defined in ADR-0003.

Every scenario needs:
- a fault run and a control run
- `scenario.yaml` with ground truth
- a `verify.sh` that keeps working while the fault is active
- README notes on deviations from reality

## Catalogue

| ID | Name | Category | Detection under test | Tier | Phase |
|---|---|---|---|---|---|
| S1 | Reddit replay: route reflectors selected by a removed label | label removed | pre-change + runtime (step) | 1 (kind 1.23), 2 to validate | 0–2 |
| S2 | Removed API versions in applied objects and manifests | API removed | pre-change (Pluto/kubent parity) | 1 | 1 |
| S3 | Admission webhook, `failurePolicy: Fail`, backend unavailable | readiness + runtime | pre-change (readiness) + runtime | 1 | 1–2 |
| S4 | CNI MTU mismatch on some nodes | runtime | cohort | 1 | 2 |
| S5 | CoreDNS misconfiguration | runtime | step and baseline | 1 | 2 |
| S6 | PodDisruptionBudget blocks node drain | readiness + rollout | pre-change (readiness) + rollout monitor | 1 | 1–2 |
| S7 | Memory pressure and OOM kills | runtime | baseline, rules | 1 | 2 |
| S8 | Bad application rollout (failing readiness) | runtime + attribution | detection **not** attributed to a cluster upgrade | 1 | 2 |
| S9 | Removed kubelet flag (`--register-schedulable`, 1.33 → 1.34) | flag removed | pre-change | 2 | 1 |
| S10 | Clean upgrade 1.34 → 1.35 (false-positive control) | none | all | 1 + 2 | 1–3 |
| S11 | Control-plane taint added in 1.24 | taint added | pre-change + runtime | 1 | 1 |
| S12 | containerd < 2.0 before 1.39 (blocked until 1.39 is released and swept) | node requirement | pre-change | 1 (old node image), 2 to validate | 1 |
| S13 | cgroup v1 before 1.35 | node requirement | pre-change | 2 | 1 |
| S14 | Bad image: a missing tag (A) and an image that crashes at start (B) | everyday incident | incident (`image_pull`, `crash_loop`) linked to the triggering change | 1 | 2–3 |
| S15 | Node outage: a worker stops | everyday incident | incident (`node_down`) with its affected pods | 1 | 2–3 |

S1, S2, S3, S6 and S11 also feed E3, where each finding's suggested fix is applied in the sandbox and the fault is then re-injected (`scenarios/remediate.sh`, `fault-scenario` skill). S8 and S10 feed E2 (attribution and false positives). S7, S8, S14 and S15 feed the incident checks (`experiment-run` skill), which test the change journal and incidents (ADR-0009) outside RQ1–RQ4.

## Tier 2: real upgrades on VMs

The recipe is in `testbed/vm/`: kubeadm on VMs, with the official upgrade flow and step events (`upgrade-replay` skill). `T2_PROVIDER` selects Multipass (local, the default) or Azure (cloud, billable).

Tier 2 scenarios set `TIER=2` and `PROFILE=tier2-vm` in `scenario.env`. `scenarios/run.sh --check` validates them: the binaries of `K8S_FROM` and `K8S_TO` must be pinned, the versions must match `CURRENT_VERSION` and `TARGET_VERSION`, and the Calico manifests must be pinned. A run is handed to `scenarios/run-t2.sh`.

The timeline differs from Tier 1 in one way. `inject.sh` or `control.sh` applies the latent change **before** `snapshot-pre`, and the real upgrade is the trigger. The pre-change ground truth is about the state the upgrade meets, and `impact_latency_s` counts from the start of the upgrade. Node facts come over SSH (`testbed/vm/nodefacts.sh`, source `vm-ssh`), because the KubePulse agent is not installed on the VMs.

**Azure and VXLAN.** The Azure fabric does not carry IP-in-IP. Tigera's Calico 3.31 docs: "VXLAN is supported in some environments where IP in IP is not (for example, Azure)" (https://docs.tigera.io/calico/3.31/networking/configuring/vxlan-ipip, retrieved 2026-12-24). On Azure, Calico therefore runs with VXLAN and no BGP (`testbed/assets/calico/installation-vxlan.yaml`), and the run manifest records `cni_mode: vxlan`.
- S1's fault needs BGP in the data path, so the S1 and S11 validations stay on local VMs.
- S9, S10 and S13 do not depend on the network and run on either provider.
- S10's spec asks for a Calico mesh. On Azure it gets VXLAN without BGP instead; on Multipass it gets the BGP + IPIP mesh.

| Scenario | Tier 2 use | Versions | Status (2026-12-24) |
|---|---|---|---|
| S1 | equivalence validation | 1.23.17 → 1.24.17 | recipe built, never run; Multipass only |
| S11 | equivalence validation | 1.23.17 → 1.24.17 | pending, same recipe as S1 |
| S9 | the scenario | 1.33.13 → 1.34.13 | **fault passed on Azure, 2026-12-24** (`results/tier2/S9-removed-kubelet-flag/fault-2`, reportable): pre-change finding matched; after the real upgrade the kubelet refused the flag and the worker went NotReady. **Control passed, 2026-12-25** (`control-1`): no high finding, no impact |
| S10 | the scenario, pre-change part; the runtime part is deferred | 1.34.13 → 1.35.12 | **ran on Azure, 2026-12-25** (`results/tier2/S10-clean-upgrade/control-1`, reportable): clean upgrade, no impact; one critical false positive per node (`k8s-1.35-kubelet-pod-infra-container-image-flag-removed`, the flag kubeadm removes during the upgrade). The runtime part is still deferred |
| S13 | the scenario | 1.34.13 → 1.35.12 | **validated on Azure, 2026-12-25** (`results/tier2/S13-cgroup-v1/fault-ignorepreflight-1`, reportable): the pre-change finding matched (`k8s-1.35-cgroup-v1-unsupported` on the cgroup v1 worker); with kubeadm's preflight skipped (`S13_IGNORE_PREFLIGHT=1`), kubelet 1.35 refused to start on cgroup v1 and the worker went NotReady 319 s after the upgrade started. In the default flow (`fault-1`), kubeadm's preflight stops the worker's upgrade before kubelet 1.35 runs. Control passed (no impact) |
| S12 | validation | 1.39 | blocked until 1.39 is released and swept |

## S1: Reddit replay (`scenarios/S1-reddit-rr/`)

**Testbed.**
- Profile `calico-rr-v1-23`: kind v0.20.0, `kindest/node:v1.23.17` (pin the digest), 1 control plane + 3 workers.
- `disableDefaultCNI: true`, pod subnet `192.168.0.0/16`.
- Calico v3.25.x via tigera-operator, with an Installation using `bgp: Enabled`, `encapsulation: IPIP` and `natOutgoing: Enabled`. IPIP keeps BGP in the data path; with VXLAN the fault does not reproduce.

**Setup** (order matters, so the cluster never lacks routes):
1. Label control-plane nodes with `node-role.kubernetes.io/master=""`. kubeadm 1.23 already does this; newer versions do not.
2. Set `spec.bgp.routeReflectorClusterID: 244.0.0.1` on each control-plane Calico Node (`calicoctl patch node`).
3. Apply the reflector peering, **then** disable the mesh:

```yaml
apiVersion: projectcalico.org/v3
kind: BGPPeer
metadata: {name: peer-with-route-reflectors}
spec:
  nodeSelector: all()
  peerSelector: has(node-role.kubernetes.io/master)
---
apiVersion: projectcalico.org/v3
kind: BGPConfiguration
metadata: {name: default}
spec: {nodeToNodeMeshEnabled: false, asNumber: 64512}
```

4. Deploy the probe DaemonSet in namespace `kubepulse-probe`: `busybox:1.36` running `httpd -f -p 8080 -h /www` from a ConfigMap, tolerating the control-plane and master taints, with tiny requests.
5. Wait until verify reports healthy.

**Fault (fault-equivalent of kubeadm 1.24).** `kubectl label nodes -l node-role.kubernetes.io/control-plane node-role.kubernetes.io/master-`

**Control.** Add, then remove, the label `kubepulse.example.io/noop=1` on the same nodes.

**Verify.**
- Metric: the cross-node pod-to-pod HTTP success ratio. Each probe pod `wget`s every pod on another node via `kubectl exec`, which runs API server → kubelet over the node network and so keeps working during the fault.
- Thresholds: healthy ≥ 0.9; impacted < 0.5; degraded otherwise.
- Evidence: BIRD routes per node (`ip route show proto bird | wc -l` inside each node container).

**Ground truth.**
- Pre-change: `k8s-1.24-kubeadm-master-label-removed` on `BGPPeer/peer-with-route-reflectors`, `spec.peerSelector`, selection `[cp] → []`, severity ≥ high (critical after adjustment).
- Runtime: impact within 300 s, and a step-mode detection aligned with the label-removal step.

**Validation.** Run one Tier 2 kubeadm 1.23 → 1.24 upgrade with the same Calico config. Record node labels and BIRD routes after each step, and confirm the label disappears and routes collapse.

**References.**
- Reddit postmortem: https://www.reddit.com/r/RedditEng/comments/11xx5o0/
- KEP-2067: https://github.com/kubernetes/enhancements/blob/master/keps/sig-cluster-lifecycle/kubeadm/2067-rename-master-label-taint/README.md

**Note.** This is a reconstruction. Reddit's exact selector expressions are not public, and a single reflector stands in for their reflector set.

## S2: Removed API versions

- **Testbed:** kind at the version **before** a removal (for example 1.24), plus a second kind cluster at the target version (1.25) for impact checks. Choose the APIs from the Deprecated API Migration Guide and verify them there. Candidates for 1.25: `policy/v1beta1` PodDisruptionBudget, `batch/v1beta1` CronJob, `policy/v1beta1` PodSecurityPolicy.
- **Setup:** `kubectl apply` manifests that use the old versions. managedFields records the client's apiVersion, and S2 also checks the reduced last-applied annotation. Also keep the same manifests in `manifests/` for `--from-manifests` analysis, plus a Helm release using them (opt-in Helm collection).
- **Fault / impact:** `kubectl apply --dry-run=server -f manifests/` against the target-version cluster fails.
- **Control:** the same manifests at current API versions.
- **Ground truth:** one `api_removed` finding per object and manifest. Pluto, kubent and kubepug are expected to match on this category (parity).

## S3: Admission webhook with `failurePolicy: Fail`

- **Setup:**
  - A ValidatingWebhookConfiguration on `pods` CREATE in all namespaces, including `kube-system`, with `failurePolicy: Fail`.
  - Its backend is a single-replica Deployment on one worker (a tiny HTTPS server; generate a self-signed CA in setup and set `caBundle`).
- **Fault:** scale the backend to 0, or cordon and drain its node.
- **Control:** scale the backend 1 → 2.
- **Verify:** create a test pod in namespace `s3-probe`. Impacted when it is rejected with a webhook error for 3 attempts in a row.
- **E3 re-injection:** use the drain variant, because an upgrade drains nodes. Scaling to 0 breaks any fix short of removing the webhook.
- **Ground truth:**
  - Pre-change readiness: `webhook_blocks_on_failure` on the webhook configuration.
  - Runtime: `webhook_failures` and `pending_pods` features rise, with a detection in step or baseline mode.

## S4: CNI MTU mismatch

- **Testbed:** the `calico-rr` profile with the full mesh on (no reflector change).
- **Fault:** lower the MTU on one worker only. Either use a per-node FelixConfiguration override for the tunnel MTU (check the key names for the pinned Calico version), or run `ip link set dev tunl0 mtu 1200` inside that node's container, then restart the probe pods on that node.
- **Control:** set the same MTU on every node.
- **Verify:** the large-payload (64 KiB) success ratio across node pairs. Impacted when it drops below 0.5 on affected pairs while small payloads stay at or above 0.9.
- **Ground truth:** a cohort-mode detection that singles out the modified node. This models a new node image with a different MTU during a node-pool upgrade.
- **Cohort membership (note, 2026-12-23).** The kind run swaps a real newer kubelet binary on the node so that core puts it in the `upgraded` cohort. A label path now exists as well: a RolloutMonitor with `spec.cohorts.upgradedSelector` puts a node in `upgraded` when its labels match, with a `node_upgrade` step at the label time (crds.md "Cohorts from node labels"), so labelling the modified node would stand for the node-pool membership without a kubelet change. The scenario's scripts are unchanged until that path has been run on kind.

## S5: CoreDNS misconfiguration

- **Fault:** edit the Corefile so the `kubernetes` plugin serves a wrong zone (for example `cluster.local.invalid`), then restart CoreDNS.
- **Control:** a harmless Corefile change (a comment) plus a restart.
- **Verify:** the in-pod DNS success ratio for `kubernetes.default.svc.cluster.local` from the probe pods.
- **Ground truth:** a step-mode detection aligned with the ConfigMap change event (recorded in the Events and timeline), plus baseline deviation of `probe_dns_success`.

## S6: PDB blocks node drain

- **Setup:** Deployment `s6-critical` (1 replica, pinned to one worker) with a PDB `minAvailable: 1`.
- **Fault:** `kubectl drain <worker> --ignore-daemonsets --timeout=300s`, run in the background by inject.sh.
- **Control:** the same drain on a worker without the pod, then uncordon.
- **Verify:** impacted when the node stays cordoned with an undrained pod and eviction-failure events for more than 120 s.
- **Ground truth:**
  - Pre-change readiness: `pdb_blocks_drain` on `PodDisruptionBudget/s6-critical`.
  - Rollout monitor: recommendation `investigate`, with reason "drain blocked".

## S7: Memory pressure and OOM kills

Pick one mechanism and record which:
- (a) a container that loops allocating memory above its 64Mi limit, giving an OOMKilled crash loop
- (b) node MemoryPressure on one kind worker, using a high `evictionHard` threshold for `memory.available` set through the kind config's kubelet configuration patch

- **Control:** the same pod under its limit.
- **Verify:** `oom_kills_rate > 0` or `MemoryPressure=True`.
- **Ground truth:** baseline and rule detections. **Not** attributed to an upgrade (there is no rollout context).

## S8: Bad application rollout

- **Setup:** Deployment `s8-web` v1, healthy.
- **Fault:** update it to v2 with a readiness probe on a wrong port, so the rollout stalls.
- **Control:** a normal update, v1 → v1.1.
- **Verify:** available replicas below desired for more than 120 s.
- **Ground truth:** a detection exists, but the timeline links it to the application rollout and no `RolloutMonitor` recommendation is raised. This is the attribution test, where Coroot's deployment tracking overlaps.

## S9: Removed kubelet flag (Tier 2)

- **Setup:** on one VM node, add a kubelet flag that the inventory shows is removed in the target version (pick a verified one from `kb/inventory/`) via the kubeadm flags file.
- **Fault:** a real upgrade of that node's kubelet.
- **Control:** the same upgrade on a node without the flag.
- **Ground truth:** a pre-change `flag_removed` finding from node facts. Validation: the kubelet fails to start and the node goes NotReady.
- **Flag chosen (2026-12-24): `--register-schedulable`**, KB entry `k8s-1.34-kubelet-register-schedulable-flag-removed` (high, verified at `kb-v1`).
  - Versions: 1.33.13 → 1.34.13, on 1 control plane and 1 worker.
  - CHANGELOG-1.34: "Removed the deprecated `--register-schedulable` command line argument from the kubelet." Kubelet v1.33.13 still defines the flag and marks it deprecated (`cmd/kubelet/app/options/options.go`). Kubelet v1.34.13 fails on an unknown flag (`cmd/kubelet/app/server.go`: "failed to parse kubelet flag").
  - Why this flag: its value `true` is the kubelet default, so it does nothing on the 1.33 node. kubeadm neither writes nor removes it, unlike `--pod-infra-container-image`, which kubeadm 1.35 removes during upgrade. And the KB entry's note asks for the failure mode to be confirmed.
  - The flag is appended to `KUBELET_KUBEADM_ARGS` in `/var/lib/kubelet/kubeadm-flags.env` on `kubepulse-t2-s9-w1`. The control appends `--v=2` the same way.
  - Status: built, never run (`scenarios/S9-removed-kubelet-flag/`).

## S10: Clean upgrade (false-positive control)

- **Tier 2:** a real kubeadm upgrade 1.N → 1.N+1 with standard workloads, Calico mesh (no legacy labels), and probes.
- **Tier 1:** every scenario's control run.
- **Ground truth:**
  - no findings at high or above, apart from those documented in `scenario.yaml`
  - no `pause` recommendation
  - no impact

S10 feeds the false-positive rates in E1 and E2.

**Tier 2 build (2026-12-24, `scenarios/S10-clean-upgrade/`).**
- **Setup:** 1.34.13 → 1.35.12, on 1 control plane and 2 workers, with Calico v3.31.7. The workloads are a Deployment `s10-web` with 3 replicas, a Service and a PDB with `maxUnavailable: 1`, plus the S1 probe DaemonSet. On Azure, Calico runs VXLAN without BGP (see "Tier 2").
- **Pre-change check:** both modes are checked like a control run. `inject.sh` and `control.sh` are no-ops.
- **The runtime part ("no `pause` recommendation") is deferred.** It needs KubePulse installed on the VMs, and moving the core image (about 1 GB) and the agent images to cloud VMs needs its own plan. `scenario.yaml` records it as `status: not_run`, with that reason.
- **Predicted analyzer behaviour (not ground truth, not whitelisted).** kubeadm 1.34 writes `--pod-infra-container-image` into every node's flags file. The analyzer is therefore expected to raise `k8s-1.35-kubelet-pod-infra-container-image-flag-removed` on every node. kubeadm 1.35 removes the flag during upgrade (CHANGELOG-1.35, PR #133778). If both happen, S10 reports a false positive for E1, and the author decides whether the KB entry should model kubeadm's cleanup.

## S11: Control-plane taint (1.24)

- **Setup:** DaemonSet `s11-agent` that tolerates only `node-role.kubernetes.io/master:NoSchedule`.
- **Fault (fault-equivalent):** `kubectl taint nodes -l node-role.kubernetes.io/control-plane node-role.kubernetes.io/control-plane:NoSchedule`, then `kubectl -n s11 rollout restart ds/s11-agent`.
- **Control:** add the matching toleration first, then do the same steps.
- **Verify:** impacted when the DaemonSet's scheduled count is below desired-including-control-plane, with control-plane pods missing.
- **Ground truth:** `k8s-1.24-kubeadm-control-plane-taint-added` on `DaemonSet/s11-agent`.

## S12: containerd < 2.0 before 1.39

- **Follows the enforcing release, now 1.39 (2026-12-17); blocked until 1.39 is released and swept.** This applies the rule below. The 1.38 sweep found that 1.38 defers again. CHANGELOG-1.38 (Deprecation, PR #144484): "Changed the `kubelet` `CRILosingSupport` metric to report `1.39.0` instead of `1.38.0` as the release where the `cgroupDriver` fallback is planned to be removed." At v1.38.0, a kubelet on a runtime without `RuntimeConfig` logs a warning and falls back to the `cgroupDriver` in its own configuration (`cmd/kubelet/app/server.go`, `getCgroupDriverFromCRI`). The feature gate named in the sneak peek is not in CHANGELOG-1.38 or in `kube_features.go` at v1.38.0. A 1.38 upgrade therefore only warns, through the low-severity entry `k8s-1.38-containerd-v1-cgroup-driver-fallback-warning`. 1.39 is unreleased, and the date has moved three times, so if 1.39 defers again S12 moves again. Sources and quotes: `kb/inventory/README.md`, section "Slice 1.38".
- **History: retargeted from 1.36 to 1.38 (author decision, 2026-12-13).** The 1.35 release blog asks for containerd 2.0 "before upgrading to the next Kubernetes version". However, CHANGELOG-1.36 (PR #136846) defers the removal of the kubelet's legacy configuration fallback to 1.37, and CHANGELOG-1.37 (PR #139121) defers it again to 1.38, "to align with containerd `v1.7` support". The v1.38 sneak-peek blog says that in 1.38 the legacy mechanism is "both deprecated and unavailable unless explicitly re-activated". The 1.38 KB sweep must confirm this against CHANGELOG-1.38 before the entry exists. If 1.38 defers again, S12 follows the release that enforces it. Sources and quotes: `kb/inventory/README.md`, section "Slice 3d".
- **Testbed:** a kind node image whose bundled containerd is 1.7.x. Check `kubectl get nodes -o wide` (CONTAINER-RUNTIME) and pick the image from kind release notes.
- **Ground truth:** `k8s-1.39-containerd-v2-required` on every such node, with target version 1.39. The id is provisional until the 1.39 sweep writes the entry.
- **Validation:** Tier 2, kubelet 1.39 on a containerd 1.7 node, recording exactly what fails, including whether re-activating the legacy mechanism avoids the failure. A kubelet 1.38 run on the same node may be recorded as the negative case: it should only warn.

## S13: cgroup v1 before 1.35 (Tier 2)

- **Testbed:** a VM booted in cgroup v1 mode on a distribution that still supports it (record the kernel parameters used).
- **Ground truth:** `k8s-1.35-cgroup-v1-unsupported` from node facts.
- **Validation:** kubelet 1.35 does not start by default. Record the kubelet log line.
- **Tier 2 build (2026-12-24, `scenarios/S13-cgroup-v1/`):**
  - **Cluster:** 1.34.13 → 1.35.12, on 1 control plane and 1 worker. Ubuntu 22.04 ships systemd 249, and its man page says `systemd.unified_cgroup_hierarchy` with a false argument falls back "to hybrid or full legacy cgroup hierarchy".
  - **Kernel parameter:** the worker gets `systemd.unified_cgroup_hierarchy=0`. The file `/etc/default/grub.d/99-kubepulse-cgroup.cfg` contains `GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX systemd.unified_cgroup_hierarchy=0"`. Then `update-grub` and a reboot. Each run records the drop-in, the parameter in `/proc/cmdline`, and `/sys/fs/cgroup`'s file-system type. That type is `tmpfs` for v1, in both the hybrid and the legacy layout.
  - **Control:** the same edit with `=1`.
  - **Not yet known:** the kubelet's exact log line. The check was not found in the v1.35.12 sources read on 2026-12-24, so it is recorded on the first run.
  - **Status:** built, never run.

## S14: Bad image (everyday incident)

- **Testbed:** the `default` profile plus a local registry container connected to the kind network (the kind docs' local-registry setup). Push `s14-web:v1` (healthy) and `s14-web:v3` (prints `FATAL: config file /etc/s14/app.yaml not found` and exits 1). Never push `v2`.
- **Setup:** Deployment `s14-web` with 3 replicas, image `v1`, a readiness probe, the default rolling update, and a Service.
- **Fault A (`image_pull`):** `kc -n s14 set image deploy/s14-web web=<registry>/s14-web:v2`.
- **Fault B (`crash_loop`):** the same with `:v3`.
- **Control:** `kc -n s14 set image deploy/s14-web web=<registry>/s14-web:v1` plus a pod-template annotation change, so a rollout happens with a healthy image.
- **Verify:** impacted when no updated replica becomes ready within 120 s of the change.
- **Ground truth:**
  - An incident of type `image_pull` (A) or `crash_loop` (B) on `apps/Deployment/s14/s14-web`, open within 4 min of inject.
  - Its `linked_changes` contains the image change, with `manager` from kubectl and `actor: user`.
  - B also attaches the new error log template.
  - No RolloutMonitor recommendation.
  - Control: no incident.
- **Analysis check** (when run): it cites the change record, and its rollback action validates. Applying the rollback in the sandbox makes the verify step pass again.

## S15: Node outage (everyday incident)

- **Testbed:** the `default` profile with a 2-replica workload spread across workers, so one worker holds pods.
- **Fault:** `docker stop <cluster>-worker2`, which is power loss for a kind node. Restore it with `docker start`. Before acting, inject.sh checks that the container belongs to the sandbox cluster (`kind get nodes --name <cluster>`). The guard hook doesn't cover `docker`, so this check is mandatory.
- **Control:** planned maintenance on the same worker: `kc cordon`, `kc drain --ignore-daemonsets`, wait, `kc uncordon`. Expect change records (cordon, uncordon) and no `node_down` incident.
- **Verify:** the node is `NotReady` and its pods are not ready.
- **Ground truth:**
  - The agent is silent within about 30 s.
  - A `node_down` incident on `Node/<cluster>-worker2` opens within 3 min, listing the affected pods.
  - Those pods don't open incidents of their own.
  - The other nodes' cross-node probes to its canary fail until the node is marked NotReady (about 40 s after the stop, when the node lifecycle controller also marks its pods not ready). After that the agents drop it as a peer, because they probe only Ready canaries (`docs/specs/agent-protocol.md`, "Remote canaries"), so probe success on the running nodes returns to 1 while the node is still down. The check samples the probes from inject onward and passes if they drop below 1 at any point in that first minute. The `node_down` incident comes from the silent agent and the node status, not from probes. Probing a node already known to be down would add no information, and it would drag down every node's probe success into a misleading cluster-wide `network` signal (decided 2026-12-22).
  - The incident resolves within `incidents.resolveAfterMinutes` of restore.
