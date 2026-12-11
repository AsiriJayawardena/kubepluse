# ADR-0003: Four-tier testbed; fault-equivalent injection validated by real upgrades

- **Status:** accepted, 2026-12-11

## Context

- kind takes the Kubernetes version from the node image and has no supported in-place upgrade.
- Managed clouds hide control-plane nodes, their upgrades are one-way, and they cost money and time.
- Experiments need many repetitions plus control runs, on both local and cloud clusters.

## Decision

| Tier | Environment | Role |
|---|---|---|
| 0 | KB fixtures and synthetic signals | Unit tests for check kinds, detectors and providers (recorded responses) |
| 1 | kind (`default`, `calico-rr`, `calico-rr-v1-23`) | Most scenario runs and all repetitions; fault-equivalent injection |
| 2 | kubeadm on VMs (local or small cloud VMs) | One real upgrade per scenario that claims equivalence; node-level scenarios (S9, S12 validation, S13); the S10 clean upgrade |
| 3 | Managed cloud (GKE Standard; EKS or AKS) | Read-only scans of real clusters (false-positive rate), install portability, node-pool upgrade runs for cohort mode, overhead at realistic scale |

Procedures and the cloud checklist live in the `upgrade-replay` skill. The guard hook plus `.claude/sandbox-contexts` stop agents from changing any cluster the user has not listed.

## Consequences

- Scenario metadata records `fault.method` and `fault.real_upgrade_validation`, so the threats-to-validity sections can say exactly what was validated.
- Cloud spend stays small, because repetitions run on kind.
- Managed control planes make some scenarios (S1, S11) inapplicable in Tier 3. That is a finding about scope, not a bug.
