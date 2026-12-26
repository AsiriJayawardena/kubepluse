# Senior review of design doc v0.1: changes for v0.2

Reviewed 2026-12-11. The scope is unchanged: everything in v0.1 is built (ADR-0001). Each item below sharpens the design. Apply them to `docs/design.md` when you cut v0.2.

## Facts checked against sources

**§2 Reddit incident: confirmed, with corrections.**
- Confirmed: the 1.23 → 1.24 upgrade, the route reflectors' nodeSelector and peerSelector targeting `node-role.kubernetes.io/master`, and the 314-minute outage on 14 March 2023.
- Confirmed: the reflector configuration was undocumented and not in version control, and only the largest, oldest clusters used route reflectors. That is why non-production upgrade tests never hit it.
- Recovery: Kubernetes has no downgrade path, so the team restored from backup.
- Source: the r/RedditEng postmortem (21 Mar 2023). Upstream: KEP-2067 and the kubernetes-dev announcement that 1.24 removes the label from nodes.

**§2 Lesson 2 needs rewording.** The postmortem describes about two quiet minutes, then route loss on every node after the first control-plane node went through its upgrade, and API-server log volume spiked about five minutes after the start. There was no later step left to pause.
- **Rewrite:** runtime signals shorten time to detect and diagnose for S1-class failures, while prevention needs pre-change analysis. RQ2 still matters for node-local regressions and for stopping later steps of slower failures.

**§16 Toto: confirmed.** arXiv 2505.14766: 151M parameters, Apache-2.0, weights at `Datadog/Toto-Open-Base-1.0`. BOOM has 350M observations across 2,807 series.

## Design changes (all additive)

1. **RQ2 gets a third mode.** Cohort comparison is blind to cluster-wide breaks caused by one step: in S1 every node loses routes at once. Add **rollout-step correlation** (change points on cluster-level signals aligned to step timestamps) next to the cohort and baseline modes. Position RQ2 against Gandalf (NSDI '20) and SCWarn (ESEC/FSE '21).
2. **The analyzer works on snapshots** (ADR-0002). Informers feed a cluster cache that produces snapshots continuously. The analyzer is a pure function, so the same code runs in the CLI, CI, experiments and the service.
3. **Counterfactual checks and a typed KB** (ADR-0002) with 12 check kinds:
   - version changes
   - add-on compatibility matrices (Calico, Cilium, CoreDNS, ingress-nginx, metrics-server)
   - **readiness rules** for any upgrade: PDBs blocking drains (S6) and fragile webhooks (S3) now have a pre-change side as well
4. **API-removal detection needs client API versions.** Keep reduced `managedFields` (manager, operation, apiVersion, time) and the apiVersion from last-applied in snapshots, and add `--from-manifests` and opt-in Helm-release modes. Otherwise there is no parity with Pluto on S2.
5. **Failure-aware agent, completed** (ADR-0004):
   - a control channel through the API server (Lease, `NodeReport`) that survives CNI failure
   - a data channel through an OTel Collector sidecar with a persistent queue
   - a canary DaemonSet on the pod network, so a hostNetwork agent can actually measure pod-network health
6. **Node facts** come from the agent as `NodeFacts` objects (cgroup mode, runtime, kubelet flags and config, static-pod flags, CNI MTU), because some upgrade requirements are invisible in Node status.
7. **§4 "Install on any conformant cluster" needs stated exceptions.**
   - GKE Autopilot rejects hostNetwork and allows hostPath only under `/var/log/`.
   - EKS Fargate does not run DaemonSets (check current AWS docs).
   - OpenShift needs an SCC.
   - With `agent.enabled=false` the analysis still works.
8. **§11 testbed: four tiers** (ADR-0003). kind cannot upgrade in place.
   - Use fault-equivalent injection on kind, validated once per scenario by a real kubeadm upgrade on VMs.
   - 1.23 node images need kind v0.20.0.
   - Community packages (pkgs.k8s.io) start at 1.24, so 1.23 VMs need release binaries. Check this before relying on it.
9. **§11 scenarios: add current semantic changes.** S11 (the control-plane taint added in 1.24), S12 (the kubelet needs containerd ≥ 2.0; first planned for 1.36, enforcement deferred to 1.37 by CHANGELOG-1.36, to 1.38 by CHANGELOG-1.37 and to 1.39 by CHANGELOG-1.38, so S12 was withdrawn on 2026-12-26 without a run), S13 (1.35 drops cgroup v1 by default). This keeps the evaluation current beyond the 2023 incident.
10. **§12 evaluation validity.**
    - E1: build the inventory before the scenarios, freeze the KB, add a held-out incident study, compare per category (API scanners target APIs by design), and check determinism.
    - E2: fit on control runs only; report false positives per hour and overhead.
    - E3/E4: freeze prompts; measure correctness by applying the patch, re-injecting the fault and re-running verify; use human grading as a supplement.
11. **§7.5 remediation contract.** Grounding packs with cited item ids, an evidence check, and a sandbox apply-then-inject test (ADR-0005). Compare with AIOpsLab-style harnesses for comparability.
12. **§3 positioning table: add:**
    - Chkk (commercial Upgrade Copilot and Risk Ledger), the closest prior art for RQ1
    - Red Hat Insights Upgrade Risks
    - provider pre-upgrade checks
    - AIOpsLab, Gandalf, SCWarn
    - Coroot's deployment tracking: it detects app rollouts via kube-state-metrics and compares releases, which overlaps S8 attribution
13. **Naming.** The working name "Sentinel" collided with Microsoft Sentinel and HashiCorp Sentinel, so the project is now **KubePulse** (ADR-0007). That name is also in use in the Kubernetes space (ADR-0007 lists the projects), so confirm or change it before any public release. The API group `kubepulse.example.io` is a placeholder.
14. **Everyday incidents.** The design centres on upgrades, but KubePulse watches all the time. It now records every config change as it happens and opens incidents for everyday failures, such as bad images, crash loops and node outages. Fixed rules name the likely cause, and an LLM analysis is optional (ADR-0009, scenarios S14 and S15). K8sGPT and HolmesGPT already explain incidents with LLMs, so this is a product feature, reported apart from RQ1–RQ4.

## Answers to §15 open questions

| Question | Answer |
|---|---|
| Does the Reddit postmortem match? | Yes, apart from Lesson 2 (above) |
| Knowledge-base format? | Typed YAML with a JSON Schema (ADR-0002); LLM-assisted extraction in Phase 3 uses the schema as its target |
| eBPF networking data needed? | Not initially. Canary probes, hostmetrics and kube-state-metrics cover S1–S8. Add eBPF from an existing tool only if E2 shows a gap |
| Agent: custom or OTel Collector? | Both, as two containers in one pod: a small Go agent for node logic plus a stock OTel Collector sidecar for transport and buffering (ADR-0004) |
| How much dashboard for the research vs the product? | The full eight views for the product (Phase 4), incidents included. The papers need only Fig. 1 (architecture) and the S1 timeline, both generated from results |
| License and name? | Apache-2.0, for compatibility with the Kubernetes ecosystem; rename before public release |
