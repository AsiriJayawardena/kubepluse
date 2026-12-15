import type { Severity } from '../../api/types';

/** Highest first, the order findings sort in (data-formats §4). */
export const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info'] as const satisfies readonly Severity[];

// Compile-time check: SEVERITIES lists every severity the API can return.
type MissingSeverity = Exclude<Severity, (typeof SEVERITIES)[number]>;
export const severitiesComplete: [MissingSeverity] extends [never] ? true : never = true;

export const SEVERITY_LABEL: Readonly<Record<Severity, string>> = {
  critical: 'Critical',
  high: 'High',
  medium: 'Medium',
  low: 'Low',
  info: 'Info',
};

const RANK: Readonly<Record<Severity, number>> = { critical: 4, high: 3, medium: 2, low: 1, info: 0 };

export function severityRank(severity: Severity): number {
  return RANK[severity];
}

/** Sort comparator: highest severity first. */
export function compareSeverity(a: Severity, b: Severity): number {
  return RANK[b] - RANK[a];
}

export function isSeverity(value: unknown): value is Severity {
  return typeof value === 'string' && value in RANK;
}
