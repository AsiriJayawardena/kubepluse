import type { Finding, Severity } from '../../api/types';
import { severityRank } from '../../components/status/severity';

/**
 * Findings that say the same thing about different objects, shown as one row: "Kubernetes 1.35 is
 * the last release to support containerd 1.x · affects 3 nodes" (docs/specs/ui-design.md,
 * "Findings"). A group is one KB entry, one severity, one status, one field and one message
 * pattern: the message with the object's own name masked.
 */
export interface FindingGroup {
  key: string;
  kbId: string;
  severity: Severity;
  status: Finding['status'];
  field: string | null;
  /** The message with the object's name replaced by MASK (a group of one keeps its message). */
  pattern: string;
  /** In input order; at least one. */
  findings: Finding[];
}

/** Stands for each object's name in a group's message: "The kubelet configuration on ‹name› sets…". */
export const MASK = '‹name›';

/** The message with the object's references (Kind/ns/name, ns/name, name) replaced by MASK. */
export function messagePattern(finding: Finding): string {
  const { kind, namespace, name } = finding.object;
  const forms = [namespace ? `${kind}/${namespace}/${name}` : `${kind}/${name}`, namespace ? `${namespace}/${name}` : null, name]
    .filter((form): form is string => Boolean(form))
    // Longest first, so "Kind/ns/name" is masked whole, not as "Kind/ns/…".
    .sort((a, b) => b.length - a.length);
  let text = finding.message;
  for (const form of forms) text = text.split(form).join(MASK);
  return text;
}

function groupKey(finding: Finding): string {
  return [finding.kb_id, finding.severity, finding.status, finding.field ?? '', messagePattern(finding)].join('\u0000');
}

/**
 * Groups findings, keeping the order in which each group first appears. A group of one keeps its
 * own message and id as key; only a real group shows the masked pattern.
 */
export function groupFindings(findings: readonly Finding[]): FindingGroup[] {
  const groups = new Map<string, FindingGroup>();
  for (const finding of findings) {
    const key = groupKey(finding);
    const group = groups.get(key);
    if (group) {
      group.findings.push(finding);
      continue;
    }
    groups.set(key, {
      key,
      kbId: finding.kb_id,
      severity: finding.severity,
      status: finding.status,
      field: finding.field ?? null,
      pattern: messagePattern(finding),
      findings: [finding],
    });
  }
  return [...groups.values()].map((group) => {
    const [only] = group.findings;
    return group.findings.length === 1 && only ? { ...group, key: only.id, pattern: only.message } : group;
  });
}

/** One group per finding: the ungrouped view, through the same table. */
export function singleGroups(findings: readonly Finding[]): FindingGroup[] {
  return findings.map((finding) => ({
    key: finding.id,
    kbId: finding.kb_id,
    severity: finding.severity,
    status: finding.status,
    field: finding.field ?? null,
    pattern: finding.message,
    findings: [finding],
  }));
}

/** Plural of a Kubernetes kind: Node → nodes, NetworkPolicy → NetworkPolicies, Ingress → Ingresses. */
export function pluralKind(kind: string, count: number): string {
  if (kind === 'Node') return count === 1 ? 'node' : 'nodes';
  if (count === 1) return kind;
  if (/[^aeiou]y$/.test(kind)) return `${kind.slice(0, -1)}ies`;
  if (/(s|x|ch|sh)$/.test(kind)) return `${kind}es`;
  return `${kind}s`;
}

/** "3 nodes", "2 PodDisruptionBudgets", or "4 objects" when the kinds differ. */
export function affectedLabel(group: FindingGroup): string {
  const count = group.findings.length;
  const kinds = new Set(group.findings.map((f) => f.object.kind));
  const [only] = kinds;
  if (kinds.size === 1 && only) return `${count} ${pluralKind(only, count)}`;
  return `${count} objects`;
}

/** Highest severity first (the default order), as a sort value. */
export function groupSeverityValue(group: FindingGroup): number {
  return -severityRank(group.severity);
}
