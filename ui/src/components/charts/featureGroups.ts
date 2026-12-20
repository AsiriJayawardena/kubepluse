/**
 * The series catalogue's probe features and how pickers group them (docs/specs/api.md, "Series
 * catalogue"): `probe_success:<probe>`, `probe_failure_rate:<probe>` and
 * `probe_failure_rate:<probe>:<reason>` for each of the four probes and five failure reasons.
 */

export interface ProbeInfo {
  id: string;
  name: string;
}

/** The four probes the agent and canary run. */
export const PROBES: readonly ProbeInfo[] = [
  { id: 'cross_node_host', name: 'Host cross-node' },
  { id: 'cross_node_pod', name: 'Pod cross-node' },
  { id: 'dns', name: 'DNS' },
  { id: 'large_payload', name: 'Large payload' },
];

/** The reasons a probe can fail with: they add up to the probe's failure rate. */
export const FAILURE_REASONS = ['timeout', 'dns', 'refused', 'http_status', 'other'] as const;
export type FailureReason = (typeof FAILURE_REASONS)[number];

export const REASON_NAME: Readonly<Record<FailureReason, string>> = {
  timeout: 'Timeout',
  dns: 'DNS error',
  refused: 'Connection refused',
  http_status: 'HTTP status',
  other: 'Other',
};

export const failureRateFeature = (probe: string, reason?: FailureReason): string =>
  reason ? `probe_failure_rate:${probe}:${reason}` : `probe_failure_rate:${probe}`;

export interface FeatureGroup {
  label: string;
  features: string[];
}

function groupLabel(feature: string): string {
  if (feature.startsWith('probe_success:')) return 'Probe success';
  if (feature.startsWith('probe_failure_rate:')) {
    // `probe_failure_rate:<probe>` has two parts, `…:<probe>:<reason>` three.
    return feature.split(':').length > 2 ? 'Probe failure reasons' : 'Probe failure rate';
  }
  if (feature.startsWith('probe_latency')) return 'Probe latency';
  if (['node_cpu', 'node_memory', 'pod_restarts'].includes(feature)) return 'Node resources';
  return 'Other';
}

const ORDER = ['Probe success', 'Probe failure rate', 'Probe failure reasons', 'Probe latency', 'Node resources', 'Other'];

/** Features grouped for a picker, in a fixed group order, each group in the catalogue's order. */
export function groupFeatures(features: readonly string[]): FeatureGroup[] {
  const groups = new Map<string, string[]>();
  for (const feature of features) {
    const label = groupLabel(feature);
    groups.set(label, [...(groups.get(label) ?? []), feature]);
  }
  return ORDER.filter((l) => groups.has(l)).map((label) => ({ label, features: groups.get(label) ?? [] }));
}
