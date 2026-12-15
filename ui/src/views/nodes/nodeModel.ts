/**
 * Readers for a node's `facts` (NodeFacts record, data-formats §2) and `report` (NodeReport
 * status, crds.md). Core's OpenAPI document types both as free-form objects, so these narrow them
 * at runtime: an absent or malformed field reads as null ("not reported yet"), never as a default.
 * Once core types them in OpenAPI, replace these with the generated types.
 */
import type { AgentStatus, Node } from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';

type Dict = Record<string, unknown>;

function isDict(value: unknown): value is Dict {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function strings(value: unknown): string[] | null {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : null;
}

// ------------------------------------------------------------------ facts

export interface FactsView {
  source: string | null;
  collectedAt: string | null;
  kernel: string | null;
  osImage: string | null;
  /** `containerd 1.7.18` */
  runtime: string | null;
  /** `v2 (cgroup2fs)` */
  cgroup: string | null;
  kubeletVersion: string | null;
  cniConfigFiles: string[] | null;
  cniMtu: number | null;
  staticPods: { component: string; image: string | null }[] | null;
  kernelModules: string[] | null;
}

export function readFacts(facts: Node['facts']): FactsView | null {
  if (!isDict(facts)) return null;
  const runtime = isDict(facts.runtime) ? facts.runtime : {};
  const cgroup = isDict(facts.cgroup) ? facts.cgroup : {};
  const kubelet = isDict(facts.kubelet) ? facts.kubelet : {};
  const cni = isDict(facts.cni) ? facts.cni : null;

  const runtimeName = str(runtime.name);
  const runtimeVersion = str(runtime.version);
  const cgroupVersion = str(cgroup.version);
  const cgroupFs = str(cgroup.fs_type);

  return {
    source: str(facts.source),
    collectedAt: str(facts.collected_at),
    kernel: str(facts.kernel),
    osImage: str(facts.os_image),
    runtime: runtimeName ? [runtimeName, runtimeVersion].filter(Boolean).join(' ') : null,
    cgroup: cgroupVersion ? (cgroupFs ? `${cgroupVersion} (${cgroupFs})` : cgroupVersion) : cgroupFs,
    kubeletVersion: str(kubelet.version),
    cniConfigFiles: cni ? strings(cni.config_files) : null,
    cniMtu: cni ? num(cni.mtu) : null,
    staticPods: Array.isArray(facts.static_pods)
      ? facts.static_pods.filter(isDict).map((pod) => ({
          component: str(pod.component) ?? 'unknown',
          image: str(pod.image),
        }))
      : null,
    kernelModules: strings(facts.kernel_modules),
  };
}

// ------------------------------------------------------------------ report

export interface ProbesView {
  crossNodeSuccess: number | null;
  dnsSuccess: number | null;
  largePayloadSuccess: number | null;
  apiServerLatencyMs: number | null;
}

export interface UpgradeWindowView {
  active: boolean;
  since: string | null;
  reasons: string[];
}

export interface ConditionView {
  type: string;
  status: string;
  reason: string | null;
  message: string | null;
  lastTransitionTime: string | null;
}

export interface ReportView {
  agentVersion: string | null;
  reportedAt: string | null;
  probes: ProbesView | null;
  upgradeWindow: UpgradeWindowView | null;
  conditions: ConditionView[];
}

export function readReport(report: Node['report']): ReportView | null {
  if (!isDict(report)) return null;
  const probes = isDict(report.probes)
    ? {
        crossNodeSuccess: num(report.probes.crossNodeSuccess),
        dnsSuccess: num(report.probes.dnsSuccess),
        largePayloadSuccess: num(report.probes.largePayloadSuccess),
        apiServerLatencyMs: num(report.probes.apiServerLatencyMs),
      }
    : null;
  const upgradeWindow = isDict(report.upgradeWindow)
    ? {
        active: report.upgradeWindow.active === true,
        since: str(report.upgradeWindow.since),
        reasons: strings(report.upgradeWindow.reasons) ?? [],
      }
    : null;
  const conditions = Array.isArray(report.conditions)
    ? report.conditions.filter(isDict).map((c) => ({
        type: str(c.type) ?? 'Unknown',
        status: str(c.status) ?? 'Unknown',
        reason: str(c.reason),
        message: str(c.message),
        lastTransitionTime: str(c.lastTransitionTime),
      }))
    : [];
  return {
    agentVersion: str(report.agentVersion),
    reportedAt: str(report.reportedAt),
    probes,
    upgradeWindow,
    conditions,
  };
}

/**
 * Probe ratios to show. Cross-node is always listed, as null when absent: the agent reports it
 * only when the canary's pod-to-pod data exists (crds.md, NodeReport "Probes"), so an absent value
 * means "no data", never "healthy". DNS and large payload are listed only when present (they are
 * omitted when their probe is disabled).
 */
export function probeRatios(probes: ProbesView | null): { label: string; value: number | null }[] {
  const ratios: { label: string; value: number | null }[] = [
    { label: 'Cross-node', value: probes?.crossNodeSuccess ?? null },
  ];
  if (probes?.dnsSuccess !== null && probes?.dnsSuccess !== undefined) ratios.push({ label: 'DNS', value: probes.dnsSuccess });
  if (probes?.largePayloadSuccess !== null && probes?.largePayloadSuccess !== undefined) {
    ratios.push({ label: 'Large payload', value: probes.largePayloadSuccess });
  }
  return ratios;
}

// ------------------------------------------------------------------ canary peers

const CANARY_FAILURE: Readonly<Record<string, string>> = {
  Forbidden: 'the canary refused the peer list (403, unexpected source address)',
  Unauthorized: 'the canary refused the agent token (401)',
  Unreachable: 'the local canary did not respond',
  Rejected: 'the canary rejected the peer list (400, 413 or 415)',
  Error: 'delivery failed',
  NoLocalCanary: 'no canary pod is running on this node',
};

export interface CanaryPeersView {
  state: StateKind;
  /** Short label for tables: "Canary peers delivered", "Canary mesh down: Unreachable". */
  label: string;
  /** One sentence on what it means. */
  explanation: string;
  status: string;
  reason: string | null;
  message: string | null;
}

/**
 * The `CanaryPeers` condition (crds.md, NodeReport "Conditions"): whether the agent delivered the
 * peer list to the local canary. `False` means the canary mesh is down for this node and shows as
 * a warning. Null when the condition is absent (canary disabled, or an older agent).
 */
export function canaryPeers(report: ReportView | null): CanaryPeersView | null {
  const condition = report?.conditions.find((c) => c.type === 'CanaryPeers');
  if (!condition) return null;
  const { status, reason, message } = condition;
  if (status === 'True') {
    return {
      state: 'ok',
      label: 'Canary peers delivered',
      explanation: 'The local canary has the current peer list.',
      status,
      reason,
      message,
    };
  }
  if (status === 'False') {
    const why = (reason && CANARY_FAILURE[reason]) ?? 'delivery failed';
    return {
      state: 'investigate',
      label: `Canary mesh down: ${reason ?? 'unknown reason'}`,
      explanation: `The agent could not deliver the peer list to the local canary: ${why}. Pod-to-pod probes from this node have no data.`,
      status,
      reason,
      message,
    };
  }
  return {
    state: 'progress',
    label: 'Canary peers pending',
    explanation: 'The agent has not delivered a peer list to the local canary yet.',
    status,
    reason,
    message,
  };
}

// ------------------------------------------------------------------ states

export function readyState(ready: boolean | null | undefined): { state: StateKind; label: string } {
  if (ready === true) return { state: 'ok', label: 'Ready' };
  if (ready === false) return { state: 'failed', label: 'Not ready' };
  return { state: 'unknown', label: 'Unknown' };
}

export function agentState(agent: AgentStatus): { state: StateKind; label: string } {
  switch (agent.state) {
    case 'reporting':
      return { state: 'ok', label: 'Reporting' };
    case 'silent':
      return { state: 'investigate', label: 'Silent' };
    default:
      return { state: 'unknown', label: 'Missing' };
  }
}

/**
 * The heartbeat Lease age now: core's age at fetch time plus the time since. Uses core's clock
 * only, so browser clock skew doesn't matter.
 */
export function leaseAgeNow(agent: AgentStatus, fetchedAt: number, now: number): number | null {
  if (agent.lease_age_seconds === null || agent.lease_age_seconds === undefined) return null;
  return agent.lease_age_seconds + Math.max(0, now - fetchedAt) / 1_000;
}

/** `node-role.kubernetes.io/control-plane:NoSchedule`, `dedicated=gpu:NoExecute`. */
export function taintLabel(taint: Record<string, unknown>): string {
  const key = str(taint.key) ?? '?';
  const value = str(taint.value);
  const effect = str(taint.effect);
  return `${key}${value ? `=${value}` : ''}${effect ? `:${effect}` : ''}`;
}
