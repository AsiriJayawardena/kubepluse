import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { criticalFinding, findingDetailFixture, pdbFinding } from '../../test/fixtures';
import { S14_INCIDENT_ID, S15_INCIDENT_ID } from '../../test/incidentFixtures';
import { renderRoute } from '../../test/render';

const link = () => screen.findByRole('link', { name: 'Show on the map' });

describe('Show on the map', () => {
  it.each([
    ['a node', '/nodes/cp-1', '/map?pick=node:cp-1'],
    ['a workload', '/workloads/shop/Deployment/web', '/map?pick=app:apps/Deployment/shop/web'],
    ['an incident about a workload', `/incidents/${S14_INCIDENT_ID}`, '/map?pick=app:apps/Deployment/shop/web'],
    ['an incident about a node', `/incidents/${S15_INCIDENT_ID}`, '/map?pick=node:worker-2'],
    ['a finding about a setting that picks nodes', `/findings/${criticalFinding.id}`, '/map?pick=setting:crd.projectcalico.org/BGPPeer//peer-with-route-reflectors'],
  ])('leads from %s to its part', async (_, page, target) => {
    renderRoute(page);
    expect(await link()).toHaveAttribute('href', target);
  });

  it('leads from a finding about a budget to the guard', async () => {
    renderRoute(`/findings/${pdbFinding.id}`, { api: { 'GET /api/v1/findings/:id': { body: { ...findingDetailFixture, ...pdbFinding } } } });
    expect(await link()).toHaveAttribute('href', '/map?pick=guard:policy/PodDisruptionBudget/shop/pinned');
  });

  it('is left out for an object that the map does not draw', async () => {
    const finding = { ...findingDetailFixture, object: { apiVersion: 'v1', kind: 'ConfigMap', namespace: 'shop', name: 'settings' }, evidence: {} };
    renderRoute(`/findings/${finding.id}`, { api: { 'GET /api/v1/findings/:id': { body: finding } } });
    expect(await screen.findByRole('heading', { level: 1, name: finding.kb_entry?.title })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Show on the map' })).not.toBeInTheDocument();
  });
});
