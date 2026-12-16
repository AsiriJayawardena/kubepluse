import { describe, expect, it } from 'vitest';

import type { Finding } from '../../api/types';
import { criticalFinding, pdbFinding } from '../../test/fixtures';
import { affectedLabel, groupFindings, MASK, messagePattern, pluralKind, singleGroups } from './findingGroups';

function nodeFinding(name: string, overrides: Partial<Finding> = {}): Finding {
  return {
    ...criticalFinding,
    id: `f_${name}`,
    kb_id: 'k8s-1.34-containerd-v1-support-ending',
    severity: 'low',
    object: { apiVersion: 'v1', kind: 'Node', namespace: null, name },
    field: 'status.nodeInfo.containerRuntimeVersion',
    message: `Node ${name} reports container runtime containerd://1.7.18. Kubernetes 1.34 still supports containerd 1.x.`,
    ...overrides,
  };
}

describe('messagePattern', () => {
  it("masks the object's name", () => {
    expect(messagePattern(nodeFinding('worker-1'))).toBe(
      `Node ${MASK} reports container runtime containerd://1.7.18. Kubernetes 1.34 still supports containerd 1.x.`,
    );
  });

  it('masks Kind/ns/name whole, before ns/name and name', () => {
    const finding = { ...pdbFinding, message: 'PodDisruptionBudget/shop/pinned allows 0 disruptions; shop/pinned blocks worker-1.' };
    expect(messagePattern(finding)).toBe(`${MASK} allows 0 disruptions; ${MASK} blocks worker-1.`);
  });
});

describe('groupFindings', () => {
  it('groups findings with the same KB entry and message pattern: one row that affects 3 nodes', () => {
    const findings = [nodeFinding('cp'), pdbFinding, nodeFinding('worker-1'), nodeFinding('worker-2')];
    const groups = groupFindings(findings);

    expect(groups).toHaveLength(2);
    const [containerd, pdb] = groups;
    expect(containerd?.findings.map((f) => f.object.name)).toEqual(['cp', 'worker-1', 'worker-2']);
    expect(containerd?.pattern).toContain(MASK);
    expect(affectedLabel(containerd!)).toBe('3 nodes');
    // A group of one keeps its own message and its finding id as key.
    expect(pdb?.findings).toEqual([pdbFinding]);
    expect(pdb?.pattern).toBe(pdbFinding.message);
    expect(pdb?.key).toBe(pdbFinding.id);
  });

  it('keeps findings apart when the message differs beyond the name, or severity, status or field differ', () => {
    const groups = groupFindings([
      nodeFinding('a'),
      nodeFinding('b', { message: 'Node b reports container runtime containerd://1.6.0. Kubernetes 1.34 still supports containerd 1.x.' }),
      nodeFinding('c', { severity: 'medium' }),
      nodeFinding('d', { status: 'resolved' }),
      nodeFinding('e', { field: 'other.field' }),
    ]);
    expect(groups).toHaveLength(5);
  });

  it('singleGroups gives one row per finding (the ungrouped view)', () => {
    const rows = singleGroups([nodeFinding('a'), nodeFinding('b')]);
    expect(rows.map((r) => r.findings.length)).toEqual([1, 1]);
    expect(rows[0]?.pattern).toBe(nodeFinding('a').message);
  });
});

describe('affectedLabel and pluralKind', () => {
  it.each([
    ['Node', 1, 'node'],
    ['Node', 3, 'nodes'],
    ['PodDisruptionBudget', 2, 'PodDisruptionBudgets'],
    ['NetworkPolicy', 2, 'NetworkPolicies'],
    ['Ingress', 2, 'Ingresses'],
    ['Deployment', 1, 'Deployment'],
  ] as const)('%s × %d → %s', (kind, count, expected) => {
    expect(pluralKind(kind, count)).toBe(expected);
  });

  it('says "objects" when the kinds differ', () => {
    const [group] = groupFindings([
      { ...pdbFinding, id: 'a', message: 'same' },
      { ...pdbFinding, id: 'b', message: 'same', object: { ...pdbFinding.object, kind: 'Deployment' } },
    ]);
    expect(affectedLabel(group!)).toBe('2 objects');
  });
});
