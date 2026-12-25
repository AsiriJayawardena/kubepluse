"""What each scenario diagram shows, taken from scenarios/<id>/scenario.yaml and README.md, and for the
planned scenarios (S12) from docs/specs/scenarios.md only. No measured numbers.

Element ids inside a cluster: nodes are n0, n1, ... and pods n0p0, ...; objects o0, o1, ...; the
cluster itself is c0 (c1 for a second cluster). `fault_on` and `impact_on` name the element that gets
the F and I markers.
"""

from __future__ import annotations

KP = ("kp", "KubePulse agent + canary")  # KubePulse pods on a node (runtime and incident scenarios)

RUN = [
    {
        "id": "S1", "file": "S1-reddit-rr",
        "title": "S1. Reddit replay: route reflectors selected by a removed label",
        "meta": "Tier 1, kind, Kubernetes 1.23 to 1.24 (profile calico-rr-v1-23); Calico v3.25, BGP with "
                "IPIP, node-to-node mesh off; category label_removed",
        "clusters": [{
            "label": "kind cluster, Calico (BGP, one route reflector)",
            "objects": [
                ("step", "**BGPPeer** peer-with-route-reflectors: nodeSelector all(), peerSelector "
                         "has(node-role.kubernetes.io/master)"),
                ("step", "**BGPConfiguration** default: node-to-node mesh off; **probe** DaemonSet "
                         "(busybox httpd) on every node"),
            ],
            "nodes": [
                ("control-plane", "master label; route reflector", [("pod", "probe")]),
                ("worker", "", [("pod", "probe")]),
                ("worker2", "", [("pod", "probe")]),
                ("worker3", "", [("pod", "probe")]),
            ],
        }],
        "fault_on": "n0", "impact_on": "c0",
        "fault": "**Fault** (fault-equivalent): kubectl label nodes -l node-role.kubernetes.io/control-plane "
                 "node-role.kubernetes.io/master-",
        "impact": "**Impact**: the peerSelector matches no node, BGP peering collapses, BIRD routes to "
                  "remote pod blocks disappear; cross-node pod traffic fails cluster-wide "
                  "(cross_node_http_success_ratio)",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre, finding "
                 "k8s-1.24-kubeadm-master-label-removed on BGPPeer "
                 "peer-with-route-reflectors, field spec.peerSelector (selection: control-plane, then "
                 "none). Runtime, Phase 2: step mode on probe_cross_node_success at the label-removal step",
        "expected": "**Expected** (ground truth): the finding at high or above, critical after severity "
                    "adjustment; impact in the fault run",
        "equiv": "**Fault equivalence.** kubeadm upgrade apply to 1.24 removes the "
                 "node-role.kubernetes.io/master label from existing control-plane nodes (CHANGELOG-1.24). "
                 "The BGPPeer depends on nothing else the upgrade changes. Not reproduced: the new "
                 "control-plane taint (S11), static-pod restarts, kubelet upgrades, drains. Real-upgrade "
                 "validation (Tier 2) is pending.",
        "control": "**Control run.** Adds, then removes, a no-op label on the same nodes (same API calls; "
                   "selector unaffected): no impact. The finding is the same as in the fault run, since "
                   "the analysis runs before the action.",
    },
    {
        "id": "S2", "file": "S2-removed-apis",
        "title": "S2. Removed API versions in applied objects and manifests",
        "meta": "Tier 1, kind, Kubernetes 1.24 to 1.25 (source and target clusters); kindnet; category "
                "api_removed",
        "clusters": [
            {
                "label": "source cluster (kind, 1.24)",
                "objects": [
                    ("step", "**CronJob** s2-nightly, batch/v1beta1"),
                    ("step", "**PodDisruptionBudget** s2-web, policy/v1beta1"),
                    ("step", "**PodSecurityPolicy** s2-restricted, policy/v1beta1"),
                    ("note", "applied client-side, so managedFields and last-applied keep the old "
                             "apiVersion"),
                ],
                "nodes": [("control-plane", "", [])],
            },
            {
                "label": "target cluster (kind, 1.25)",
                "objects": [("note", "a real 1.25 API server: it no longer serves the three versions")],
                "nodes": [("control-plane", "", [])],
            },
        ],
        "fault_on": "c1", "impact_on": "c1",
        "fault": "**Fault**: cutover from the 1.24 API server to the 1.25 one; verify.sh then runs a "
                 "server-side dry-run apply of each manifest against 1.25",
        "impact": "**Impact**: the 1.25 server rejects the manifests (no matches for kind in version): "
                  "manifests_accepted_ratio",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre, findings (api_removed), one per "
                 "object: "
                 "k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed, "
                 "k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed, "
                 "k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed",
        "expected": "**Expected** (ground truth): the three findings, at least medium; no runtime "
                    "detection. Pluto, kubent and kubepug should agree (E1)",
        "equiv": "**Fault equivalence.** The fault is the target API server no longer serving the old "
                 "versions, and a real 1.25 kind cluster is that server, so the impact check is not an "
                 "approximation. kind cannot upgrade in place, so the upgrade is a switch of the serving "
                 "cluster. Not reproduced: migration of stored objects; the opt-in Helm-release input.",
        "control": "**Control run.** The same objects at current versions (batch/v1, policy/v1; the "
                   "PodSecurityPolicy replaced by a Pod Security Admission namespace label), then the "
                   "same cutover: no impact and no findings.",
    },
    {
        "id": "S3", "file": "S3-webhook-fail-closed",
        "title": "S3. Admission webhook with failurePolicy Fail, backend unavailable",
        "meta": "Tier 1, kind, Kubernetes 1.31 (the readiness rule applies to any upgrade); kindnet; "
                "category readiness",
        "clusters": [{
            "label": "kind cluster",
            "objects": [
                ("step", "**ValidatingWebhookConfiguration** s3-fail-closed: pod CREATE in every "
                         "namespace, kube-system included; failurePolicy Fail"),
                ("step", "**Deployment** s3-webhook: one HTTPS backend replica, its Service"),
            ],
            "nodes": [
                ("control-plane", "", []),
                ("worker", "", [("pod", "s3-webhook (only backend)")]),
                ("worker2", "", []),
            ],
        }],
        "fault_on": "n1p0", "impact_on": "o0",
        "fault": "**Fault** (direct): kubectl -n s3-webhook scale deploy/s3-webhook --replicas=0; in an "
                 "upgrade the same state follows the drain of the backend's node",
        "impact": "**Impact**: the API server rejects every pod creation, system pods included "
                  "(failed calling webhook, no endpoints available): pod_admission_success_ratio",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre (readiness rules on), finding "
                 "readiness-webhook-fail-closed "
                 "(webhook_blocks_on_failure) on ValidatingWebhookConfiguration s3-fail-closed. "
                 "Runtime, Phase 2: step mode on webhook_failures and pending_pods",
        "expected": "**Expected** (ground truth): the finding, at least medium, before the action; "
                    "impact in the fault run",
        "equiv": "**Fault equivalence.** Not a stand-in for an upgrade step: the backend becomes "
                 "unavailable, as when its node is drained. The drain variant is kept for the E3 "
                 "re-injection, because scaling to zero defeats every fix short of removing the webhook.",
        "control": "**Control run.** Scales the backend to two replicas on two workers: no impact. The "
                   "finding is still expected, since the analysis runs on the shared single-replica "
                   "precondition.",
    },
    {
        "id": "S4", "file": "S4-cni-mtu-mismatch",
        "title": "S4. CNI MTU mismatch on the upgraded node (cohort mode)",
        "meta": "Tier 1, kind, kubelet patch upgrade 1.31.2 to 1.31.4 on one worker; kindnet (profile "
                "default; the spec asks for calico-rr); KubePulse installed; category runtime",
        "clusters": [{
            "label": "kind cluster with KubePulse (core, agent, canary, VictoriaMetrics)",
            "objects": [
                ("step", "**RolloutMonitor** s4-<run id> (versions from the kubelet change)"),
                ("step", "**DaemonSet** s4-probe (busybox httpd: small and large payloads)"),
            ],
            "nodes": [
                ("control-plane", "cohort: pending", [("pod", "s4-probe"), KP]),
                ("worker", "cohort: pending", [("pod", "s4-probe"), KP]),
                ("worker2", "cordon, kubelet 1.31.4, uncordon; cohort: upgraded",
                 [("pod", "s4-probe"), KP]),
            ],
        }],
        "fault_on": "n2", "impact_on": "n2p0",
        "fault": "**Fault** (fault-equivalent), after the upgraded node settles: iptables drops packets "
                 "longer than 1200 bytes entering the canary and s4-probe pods on worker2, with no ICMP "
                 "error",
        "impact": "**Impact**: large fetches into worker2's pods hang while small ones work: "
                  "large_payload_success_into_upgraded_node",
        "catch": "**Caught by**: cohort mode (did) on probe_large_payload_success, naming worker2 only, "
                 "tied to the RolloutMonitor's rollout; the recommendation rises to investigate or pause "
                 "on cohort-mode evidence alone",
        "expected": "**Expected** (ground truth): no cohort detection names another node; step mode "
                    "silent; baseline detections reported with rollout_id null",
        "equiv": "**Fault equivalence.** The upgrade is real, so core builds the cohorts from kubelet "
                 "versions. The MTU mismatch is fault-equivalent: an IP-layer length drop without ICMP is "
                 "a PMTUD black hole (RFC 2923). Not reproduced: an interface MTU change, every pod on "
                 "the node, a node-pool replacement, the Calico profile. Tier 3 validation is pending.",
        "control": "**Control run.** The same rollout, then the same iptables rule on every node's probe "
                   "pods without a target (it counts and drops nothing): no cohort-mode detection, and "
                   "the recommendation stays continue.",
    },
    {
        "id": "S5", "file": "S5-coredns-misconfig",
        "title": "S5. CoreDNS misconfiguration: the kubernetes plugin serves the wrong zone",
        "meta": "Tier 1, kind, Kubernetes 1.31; kindnet; KubePulse installed; category runtime "
                "(baseline; the spec also asks for step)",
        "clusters": [{
            "label": "kind cluster with KubePulse (core, agent, canary, VictoriaMetrics)",
            "objects": [
                ("step", "**ConfigMap** kube-system/coredns: Corefile with kubernetes cluster.local"),
                ("step", "**DaemonSet** s5-probe (busybox) on every node"),
            ],
            "nodes": [
                ("control-plane", "", [("pod", "s5-probe"), KP]),
                ("worker", "", [("pod", "s5-probe"), KP]),
                ("worker2", "", [("pod", "s5-probe"), KP]),
            ],
        }],
        "fault_on": "o0", "impact_on": "c0",
        "fault": "**Fault** (direct): patch the Corefile to serve cluster.local.invalid, then kubectl "
                 "rollout restart deployment/coredns",
        "impact": "**Impact**: no in-cluster Service name resolves, on every node: dns_success_ratio",
        "catch": "**Caught by**: baseline mode (rules, Holt-Winters or Isolation Forest) on "
                 "probe_dns_success on every node. Informational: one network incident on the cluster, "
                 "\"DNS probes failed\", with the Corefile change as likely trigger",
        "expected": "**Expected** (ground truth): a baseline detection; the step-mode item is an expected "
                    "miss (no rollout, and a ConfigMap change is not a rollout step)",
        "equiv": "**Fault equivalence.** None needed: a direct misconfiguration. cluster.local names fall "
                 "through to the upstream resolver, which answers NXDOMAIN. KubePulse reaches its store "
                 "by ClusterIP, so cluster DNS is not on its data path. Not reproduced: a Corefile rewritten "
                 "by an upgrade tool; partial DNS failures.",
        "control": "**Control run.** The same patch and restart with a harmless comment line in the "
                   "Corefile: no probe_dns_success detection; the edit is still a change record.",
    },
    {
        "id": "S6", "file": "S6-pdb-blocks-drain",
        "title": "S6. PodDisruptionBudget blocks node drain",
        "meta": "Tier 1, kind, Kubernetes 1.31 (the readiness rule applies to any upgrade); kindnet; "
                "category readiness",
        "clusters": [{
            "label": "kind cluster",
            "objects": [
                ("step", "**Deployment** s6-critical: 1 replica, nodeSelector s6-pinned"),
                ("step", "**PodDisruptionBudget** s6-critical: minAvailable 1 (no disruption allowed)"),
            ],
            "nodes": [
                ("control-plane", "", []),
                ("worker", "label s6-pinned", [("pod", "s6-critical")]),
                ("worker2", "label s6-free", []),
            ],
        }],
        "fault_on": "n1", "impact_on": "n1p0",
        "fault": "**Fault** (direct): kubectl drain of the worker running the pod, --ignore-daemonsets, "
                 "as every rolling node upgrade does",
        "impact": "**Impact**: the eviction is refused, the drain retries until it times out, and the "
                  "node stays cordoned with the pod on it: cordoned_with_pod_seconds",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre (readiness rules on), finding "
                 "readiness-pdb-blocks-drain "
                 "(pdb_blocks_drain) on PodDisruptionBudget s6-critical. Phase 2: the rollout monitor "
                 "recommends investigate, reason drain blocked",
        "expected": "**Expected** (ground truth): the finding, at least medium, before the drain; impact "
                    "in the fault run",
        "equiv": "**Fault equivalence.** None needed: the fault is the drain itself, the same kubectl "
                 "drain that kubeadm and managed node upgrades run. Not reproduced: the kubelet upgrade "
                 "and uncordon after a successful drain; managed node-pool drain timeouts.",
        "control": "**Control run.** The same drain on the worker without the pod, then uncordon: no "
                   "impact. The finding is still expected (the analysis runs before the action).",
    },
    {
        "id": "S7", "file": "S7-memory-oom",
        "title": "S7. Memory pressure and OOM kills: a container over its memory limit",
        "meta": "Tier 1, kind, Kubernetes 1.31; kindnet; KubePulse installed; category runtime and "
                "incident (oom)",
        "clusters": [{
            "label": "kind cluster with KubePulse (core, agent, canary, VictoriaMetrics)",
            "objects": [
                ("step", "**ConfigMap** s7-alloc: target_mib, re-read by the container"),
                ("step", "**Deployment** s7-mem: 1 replica, memory request and limit 64Mi"),
            ],
            "nodes": [
                ("control-plane", "", [KP]),
                ("worker", "", [("pod", "s7-mem"), KP]),
                ("worker2", "", [KP]),
            ],
        }],
        "fault_on": "o0", "impact_on": "n1p0",
        "fault": "**Fault** (direct): kubectl patch configmap s7-alloc, target_mib 256; the container "
                 "allocates past its limit",
        "impact": "**Impact**: the container is OOMKilled, restarts and crash-loops: oom_kills",
        "catch": "**Caught by**: an oom incident on apps/Deployment/s7/s7-mem, cause rule oom, likely "
                 "trigger the change of ConfigMap s7-alloc; baseline and rules detections "
                 "(oom_kills_rate, container_restarts_max, pod_restart_rate) on the pod's node",
        "expected": "**Expected** (ground truth): no rollout, so no recommendation; every detection has "
                    "rollout_id null and the incident has during_rollout null",
        "equiv": "**Fault equivalence.** None needed: a workload's memory use outgrowing its limit (a "
                 "load change), not a bad deploy (that is S8). Not reproduced: node MemoryPressure "
                 "through evictionHard (the spec's second mechanism); a gradual leak.",
        "control": "**Control run.** Sets target_mib to 12, still under the limit: no impact and no "
                   "incident on the workload.",
    },
    {
        "id": "S8", "file": "S8-bad-app-rollout",
        "title": "S8. Bad application rollout: a readiness probe on the wrong port",
        "meta": "Tier 1, kind, Kubernetes 1.31; kindnet; KubePulse installed; category runtime and "
                "attribution",
        "clusters": [{
            "label": "kind cluster with KubePulse (core, agent, canary, VictoriaMetrics)",
            "objects": [
                ("step", "**Deployment** s8-web v1: 3 replicas, maxSurge 1, maxUnavailable 1, readiness "
                         "probe on 8080"),
                ("step", "**Service** s8-web"),
            ],
            "nodes": [
                ("control-plane", "", [KP]),
                ("worker", "", [("pod", "s8-web"), KP]),
                ("worker2", "", [("pod", "s8-web"), KP]),
            ],
        }],
        "fault_on": "o0", "impact_on": "o0",
        "fault": "**Fault** (direct): kubectl apply of s8-web v2, whose readiness probe points at 8081, "
                 "where nothing listens",
        "impact": "**Impact**: the new pods never become ready and the rolling update stalls one replica "
                  "short; the old pods keep serving: available_replica_shortfall",
        "catch": "**Caught by**: a probe_failure incident on apps/Deployment/s8/s8-web, likely trigger "
                 "the v2 apply (readinessProbe changed); nothing attributed to a cluster upgrade",
        "expected": "**Expected** (ground truth): no RolloutMonitor recommendation, rollout_id null on "
                    "every detection, during_rollout null; no detection expected (detectors score nodes "
                    "and the cluster only)",
        "equiv": "**Fault equivalence.** None needed: a direct application change. The timeline shows "
                 "the incident and the change, and no rollout step. Not reproduced: a rollout that also "
                 "breaks traffic; the same bad rollout during a cluster upgrade.",
        "control": "**Control run.** Applies v1.1 with the probe on 8080 (the same object and call): the "
                   "rollout completes and no incident opens.",
    },
    {
        "id": "S11", "file": "S11-control-plane-taint",
        "title": "S11. Control-plane taint added in 1.24",
        "meta": "Tier 1, kind, Kubernetes 1.23 to 1.24 (profile default-v1-23); kindnet; category "
                "taint_added",
        "clusters": [{
            "label": "kind cluster",
            "objects": [
                ("step", "**DaemonSet** s11-agent: tolerates only node-role.kubernetes.io/master:"
                         "NoSchedule"),
            ],
            "nodes": [
                ("control-plane", "legacy master taint (NoSchedule)",
                 [("pod", "s11-agent")]),
                ("worker", "", [("pod", "s11-agent")]),
                ("worker2", "", [("pod", "s11-agent")]),
            ],
        }],
        "fault_on": "n0", "impact_on": "n0p0",
        "fault": "**Fault** (fault-equivalent): kubectl taint the control-plane node "
                 "node-role.kubernetes.io/control-plane:NoSchedule, then kubectl rollout restart "
                 "ds/s11-agent",
        "impact": "**Impact**: the DaemonSet silently loses its control-plane pod: "
                  "agent_node_coverage_ratio",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre, finding "
                 "k8s-1.24-kubeadm-control-plane-taint-added "
                 "(toleration_missing_for_taint) on DaemonSet s11-agent",
        "expected": "**Expected** (ground truth): the finding, at least medium; no runtime detection "
                    "(the DaemonSet shrinks silently)",
        "equiv": "**Fault equivalence.** kubeadm upgrade apply to 1.24 adds that taint to existing "
                 "control-plane nodes (CHANGELOG-1.24); the scheduler and the DaemonSet controller honour "
                 "it whoever set it, and the restart stands in for the next pod recreation. Not "
                 "reproduced: the label removal (S1), restarts, the kubelet upgrade. Tier 2 validation "
                 "is pending.",
        "control": "**Control run.** Adds the matching toleration first, then the same taint and "
                   "restart: no impact. The finding is still expected (the analysis runs first).",
    },
    {
        "id": "S14", "file": "S14-bad-image",
        "title": "S14. Bad image: a missing tag (A) and an image that crashes at start (B)",
        "meta": "Tier 1, kind, Kubernetes 1.31; kindnet; KubePulse installed with a stand-in LLM "
                "provider; category everyday incident",
        "clusters": [{
            "label": "kind cluster with KubePulse (core, agent, canary, VictoriaMetrics)",
            "objects": [
                ("step", "**Deployment** s14-web: 3 replicas, image s14-web:v1, readiness probe; "
                         "**Service** s14-web"),
            ],
            "nodes": [
                ("control-plane", "", [KP]),
                ("worker", "", [("pod", "s14-web v1"), KP]),
                ("worker2", "", [("pod", "s14-web v1"), KP]),
            ],
        }],
        "external": ("**local registry** container on the kind network, outside the cluster: v1 "
                     "healthy, v3 exits 1 at start, v2 never pushed", "image pulls"),
        "fault_on": "o0", "impact_on": "o0",
        "fault": "**Fault** (direct): kubectl set image to s14-web:v2, a tag that was never pushed (A), "
                 "or to v3, which exits 1 at start (B)",
        "impact": "**Impact**: no updated replica becomes ready; the old replicas keep the Service up: "
                  "updated_ready_replicas",
        "catch": "**Caught by**: one incident on apps/Deployment/s14/s14-web, image_pull "
                 "(image_pull.not_found) for A or crash_loop for B, linked to the image change record "
                 "(kubectl, user) as its cause; a rollback to v1 computed from the record, nothing applied",
        "expected": "**Expected** (ground truth): no rollout recommendation. Variant A with the stand-in "
                    "provider: the analysis cites the change; recover.sh (opt-in) applies the "
                    "computed rollback and verify.sh must be healthy again",
        "equiv": "**Fault equivalence.** None needed: the bad image change itself, made with the same "
                 "kubectl command people use. Not reproduced: registries that answer a missing tag "
                 "differently; pulls from a remote registry.",
        "control": "**Control run.** Sets image v1 plus a pod-template annotation change, so a healthy "
                   "rollout happens: no incident of any type.",
    },
    {
        "id": "S15", "file": "S15-node-outage",
        "title": "S15. Node outage: a worker stops",
        "meta": "Tier 1, kind, Kubernetes 1.31; kindnet; KubePulse installed; category everyday incident",
        "clusters": [{
            "label": "kind cluster with KubePulse (core, agent, canary, VictoriaMetrics)",
            "objects": [
                ("step", "**Deployment** s15-web: 2 replicas on workers, preferred hostname "
                         "anti-affinity"),
            ],
            "nodes": [
                ("control-plane", "", [KP]),
                ("worker", "", [("pod", "s15-web"), KP]),
                ("worker2", "", [("pod", "s15-web"), KP]),
            ],
        }],
        "fault_on": "n2", "impact_on": "n2p0",
        "fault": "**Fault** (direct): docker stop of the worker2 node container; its kubelet, KubePulse "
                 "agent and canary and its network endpoint stop at once",
        "impact": "**Impact**: Ready turns Unknown and its s15-web pod is not ready: worker_node_ready",
        "catch": "**Caught by**: one node_down incident on worker2, cause node_down.unreachable (Ready "
                 "Unknown, agent silent), its s15-web pod among the affected pods, no incidents of its "
                 "own for the pods; it resolves once the node is back",
        "expected": "**Expected** (ground truth): the agent turns silent; the other agents' probes to the "
                    "node fail until it is NotReady",
        "equiv": "**Fault equivalence.** None needed: the machine stops. docker stop lets systemd shut "
                 "the services down first, so it is an orderly stop rather than a power cut. Not "
                 "reproduced: a network partition with the machine up; eviction after NotReady.",
        "control": "**Control run.** Planned maintenance on the same worker: cordon, drain, wait, "
                   "uncordon. No node_down incident; change records for the cordon and the uncordon.",
    },
    {
        "id": "S9", "file": "S9-removed-kubelet-flag",
        "title": "S9. Removed kubelet flag (Tier 2, a real kubeadm upgrade)",
        "meta": "Tier 2, kubeadm on cloud VMs, Kubernetes 1.33 to 1.34; Calico (VXLAN); category "
                "flag_removed; node facts collected over SSH",
        "clusters": [{
            "label": "kubeadm cluster on VMs (Tier 2)",
            "objects": [],
            "nodes": [
                ("control plane", "", []),
                ("worker", "kubelet flag --register-schedulable (deprecated in 1.33, removed in "
                           "1.34), set in kubeadm-flags.env", []),
            ],
        }],
        "fault_on": "n1", "impact_on": "n1",
        "fault": "**Fault** (a real upgrade): the official kubeadm flow to 1.34: control plane, "
                 "then drain, upgrade and uncordon of the worker",
        "impact": "**Impact**: the worker's 1.34 kubelet refuses the unknown flag and does not "
                  "start; the node goes NotReady",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre (before the upgrade), finding "
                 "k8s-1.34-kubelet-register-schedulable-flag-removed (flag_removed) on the worker",
        "expected": "**Expected** (ground truth): the finding before the upgrade; after it, the "
                    "kubelet failure and NotReady",
        "equiv": "**Equivalence**: none needed. This is the real upgrade on kubeadm VMs (Tier 2), "
                 "not a fault-equivalent injection.",
        "control": "**Control run.** The same upgrade with a harmless flag (--v=2) instead: no "
                   "finding, and the worker stays Ready.",
    },
    {
        "id": "S10", "file": "S10-clean-upgrade",
        "title": "S10. Clean upgrade (Tier 2, a real kubeadm upgrade): false-positive control",
        "meta": "Tier 2, kubeadm on cloud VMs, Kubernetes 1.34 to 1.35; Calico (VXLAN); feeds the "
                "false-positive rates of E1 and E2; the runtime part is deferred",
        "clusters": [{
            "label": "kubeadm cluster on VMs (Tier 2)",
            "objects": [("step", "standard workloads and probes; nothing wrong in the cluster")],
            "nodes": [("control plane", "", []), ("worker", "", []), ("worker2", "", [])],
        }],
        "fault_on": "c0", "impact_on": "c0",
        "fault": "**Action**: the official kubeadm upgrade to 1.35, with no fault",
        "impact": "**Validation**: no impact; every node upgraded and Ready",
        "catch": "**Expected**: no finding at high or above apart from those documented in "
                 "scenario.yaml",
        "expected": "**Tier 1 part**: every scenario's control run is a clean-change control",
        "equiv": "**Equivalence**: none needed. This is the real upgrade on kubeadm VMs (Tier 2).",
        "control": "**Run as a control.** Any high finding here is a false alarm, counted in E1.",
    },
    {
        "id": "S13", "file": "S13-cgroup-v1-before-1-35",
        "title": "S13. cgroup v1 before 1.35 (Tier 2, a real kubeadm upgrade)",
        "meta": "Tier 2, kubeadm on cloud VMs, Kubernetes 1.34 to 1.35; category node requirement; "
                "node facts collected over SSH",
        "clusters": [{
            "label": "kubeadm cluster on VMs (Tier 2)",
            "objects": [],
            "nodes": [("control plane", "cgroup v2", []),
                      ("worker", "booted with systemd.unified_cgroup_hierarchy=0 (cgroup v1)", [])],
        }],
        "fault_on": "n1", "impact_on": "n1",
        "fault": "**Fault** (a real upgrade): the official kubeadm flow to 1.35; in the variant "
                 "run the worker's kubeadm skips its own cgroup v1 preflight check",
        "impact": "**Impact**: kubelet 1.35 refuses to start on cgroup v1; the node goes NotReady "
                  "(in the default flow kubeadm's preflight stops the node upgrade first)",
        "catch": "**Caught by**: kubepulse analyze on snapshot-pre, finding "
                 "k8s-1.35-cgroup-v1-unsupported (node_requirement) on the worker",
        "expected": "**Expected** (ground truth): the finding before the upgrade; the kubelet failure "
                    "after it",
        "equiv": "**Equivalence**: none needed. This is the real upgrade on kubeadm VMs (Tier 2).",
        "control": "**Control run.** The same upgrade with the worker on cgroup v2: no cgroup finding, "
                   "and the node upgrades.",
    },
]

PLANNED = [
    {
        "id": "S12", "file": "S12-containerd-before-1-39",
        "title": "S12 (planned, blocked). containerd older than 2.0 before 1.39",
        "meta": "Tier 1 (old kind node image), Tier 2 to validate; category node requirement",
        "reason": "Blocked until Kubernetes 1.39 is released and its KB sweep writes the entry",
        "clusters": [{
            "label": "kind cluster, node image with containerd 1.7.x",
            "objects": [],
            "nodes": [("node", "container runtime containerd 1.7.x", [])],
        }],
        "fault_on": "n0", "impact_on": "n0",
        "fault": "**Change**: target version 1.39",
        "impact": "**Validation** (Tier 2): kubelet 1.39 on a containerd 1.7 node, recording what "
                  "fails; kubelet 1.38 on the same node as the negative case (it should only warn)",
        "catch": "**Expected catch**: k8s-1.39-containerd-v2-required on every such node (provisional "
                 "id until the 1.39 sweep)",
        "expected": "**Why the target moved**: CHANGELOG-1.36, 1.37 and 1.38 each deferred the removal "
                    "of the kubelet's legacy cgroup-driver fallback",
    },
]

# The overview figure: one line per scenario, grouped by what is expected to catch it.
# (id, name, fault, expected catch, planned)
OVERVIEW = [
    ("Pre-change analyzer", [
        ("S1", "Reddit replay", "kubeadm 1.24 drops the label that selects Calico route reflectors",
         "selector_depends_on_label; step", False),
        ("S2", "Removed API versions", "CronJob, PDB, PSP applied at v1beta1; 1.25 stops serving them",
         "api_removed", False),
        ("S3", "Webhook fails closed", "a Fail webhook on pod CREATE loses its only backend",
         "webhook_blocks_on_failure", False),
        ("S6", "PDB blocks drain", "a PDB allows no disruption of a single replica; the drain hangs",
         "pdb_blocks_drain", False),
        ("S11", "Control-plane taint", "kubeadm 1.24 adds a taint that a DaemonSet does not tolerate",
         "toleration_missing_for_taint", False),
        ("S9", "Removed kubelet flag", "real upgrade: kubelet 1.34 rejects a removed flag",
         "flag_removed (node facts)", False),
        ("S12", "containerd before 2.0", "planned, blocked until Kubernetes 1.39 is released",
         "KB entry pending (id provisional)", True),
        ("S13", "cgroup v1 before 1.35", "real upgrade: a cgroup v1 node meets 1.35",
         "node_requirement (node facts)", False),
    ]),
    ("Runtime detection", [
        ("S4", "CNI MTU mismatch", "large packets into the upgraded node's pods are dropped",
         "cohort mode (did)", False),
        ("S5", "CoreDNS misconfig", "the Corefile serves the wrong zone; DNS fails on every node",
         "baseline mode (step: a miss)", False),
        ("S7", "Memory, OOM kills", "a container outgrows its memory limit and crash-loops",
         "baseline, rules; oom incident", False),
    ]),
    ("Incident investigation", [
        ("S8", "Bad application rollout", "a readiness probe on the wrong port stalls the rollout",
         "probe_failure; no upgrade blamed", False),
        ("S14", "Bad image", "a never-pushed tag (A) or an image that exits at start (B)",
         "image_pull or crash_loop", False),
        ("S15", "Node outage", "a worker stops; the control is planned maintenance",
         "node_down with its pods", False),
    ]),
    ("False-positive control", [
        ("S10", "Clean upgrade", "real upgrade with no fault (1.34 to 1.35)",
         "no high finding, no pause", False),
    ]),
]
