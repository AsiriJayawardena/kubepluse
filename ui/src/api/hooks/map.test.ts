import { describe, expect, it } from 'vitest';

import { clusterMap, midUpgrade } from '../../test/mapFixtures';
import type { ClusterMap } from '../types';
import { keepUnchanged } from './map';

const ids = {
  webIncident: { id: 'i_web', type: 'image_pull', severity: 'critical' },
  nodeIncident: { id: 'i_node', type: 'node_down', severity: 'high' },
  budgetFinding: { id: 'f_pdb', kb_id: 'readiness-pdb-blocks-drain', severity: 'medium' },
  rolloutId: 'r_1',
} as const;
const answer = () => clusterMap(midUpgrade('', ids));

describe('keepUnchanged', () => {
  it('gives the same object for the same revision, so nothing is drawn again', () => {
    const before = answer();
    expect(keepUnchanged(before, answer())).toBe(before);
    expect(keepUnchanged(undefined, before)).toBe(before);
  });

  it('keeps every part that did not change', () => {
    const before = answer();
    const next: ClusterMap = { ...answer(), revision: 'another' };
    next.nodes = next.nodes.map((n) => (n.name === 'worker' ? { ...n, cordoned: true } : n));
    const kept = keepUnchanged(before, next);
    expect(kept).not.toBe(before);
    expect(kept.pods).toBe(before.pods);
    expect(kept.nodes.map((n, i) => n === before.nodes[i])).toEqual(before.nodes.map((n) => n.name !== 'worker'));
    expect(kept.nodes.find((n) => n.name === 'worker')?.cordoned).toBe(true);
  });

  it('knows a part by its key, whatever place it has in the list', () => {
    const before = answer();
    const next: ClusterMap = { ...answer(), revision: 'another' };
    next.pods = next.pods.slice(1);
    const kept = keepUnchanged(before, next);
    expect(kept.pods.every((pod, i) => pod === before.pods[i + 1])).toBe(true);
  });
});
