import { QueryClient } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { queryKeys } from '../api/queryKeys';
import { renderRoute } from '../test/render';
import { applyInvalidations, invalidationsFor } from './invalidation';
import type { StreamEvent } from './stream';

const event = (type: string, data: unknown = {}): StreamEvent => ({ type, data, id: '1' });

// One row per rule in the dashboard-ui skill, "Data and state".
const RULES: readonly [string, unknown, readonly (readonly unknown[])[]][] = [
  [
    'finding.created',
    { id: 'f_1', severity: 'critical' },
    [queryKeys.overview, queryKeys.findings.all, queryKeys.assessments.all, queryKeys.nodes.all, queryKeys.timeline.all],
  ],
  [
    'finding.resolved',
    { id: 'f_1' },
    [queryKeys.overview, queryKeys.findings.all, queryKeys.assessments.all, queryKeys.nodes.all, queryKeys.timeline.all],
  ],
  ['assessment.updated', { id: 'to-1-24', phase: 'Completed' }, [queryKeys.overview, queryKeys.assessments.all]],
  [
    'change.recorded',
    { id: 'c_1', object: 'apps/Deployment/shop/web' },
    [queryKeys.timeline.all, queryKeys.changes.all],
  ],
  [
    'change.recorded',
    { id: 'c_2', object: '/Node//cp-1' },
    [queryKeys.timeline.all, queryKeys.changes.all, queryKeys.nodes.list(), queryKeys.nodes.detail('cp-1')],
  ],
  ['agent.silent', { node: 'worker-1' }, [queryKeys.overview, queryKeys.nodes.list(), queryKeys.nodes.detail('worker-1')]],
  ['agent.recovered', { node: 'worker-1' }, [queryKeys.overview, queryKeys.nodes.list(), queryKeys.nodes.detail('worker-1')]],
  ['agent.silent', 'not an object', [queryKeys.overview, queryKeys.nodes.all]],
  ['rollout.updated', {}, [queryKeys.overview, queryKeys.rollouts.all]],
  ['recommendation.changed', {}, [queryKeys.overview, queryKeys.rollouts.all]],
  ['incident.opened', {}, [queryKeys.overview, queryKeys.incidents.all]],
  ['incident.updated', {}, [queryKeys.overview, queryKeys.incidents.all]],
  ['incident.resolved', {}, [queryKeys.overview, queryKeys.incidents.all]],
  ['analysis.updated', {}, [queryKeys.overview, queryKeys.incidents.all]],
  [
    'detection.created',
    { id: 'd_1', entity_kind: 'node', entity: 'cp-1', risk: 0.8 },
    [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.list(), queryKeys.nodes.detail('cp-1')],
  ],
  [
    'detection.created',
    { id: 'd_2', entity_kind: 'cluster', entity: 'cluster', risk: 0.7 },
    [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.all],
  ],
  ['detection.created', {}, [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.all]],
  ['remediation.updated', {}, [queryKeys.remediations.all, queryKeys.findings.all]],
  ['something.else', {}, []],
];

describe('detection.created and the series queries', () => {
  it('never invalidates a series query, so no chart is refetched or redrawn by it', () => {
    for (const data of [{ entity_kind: 'node', entity: 'cp-1' }, {}, 'junk']) {
      const keys = invalidationsFor({ type: 'detection.created', id: '1', data });
      expect(keys.some((k) => k[0] === 'series')).toBe(false);
    }
  });
});

describe('invalidationsFor', () => {
  it.each(RULES)('%s %j invalidates the matching queries', (type, data, keys) => {
    expect(invalidationsFor(event(type, data))).toEqual(keys);
  });
});

describe('applyInvalidations', () => {
  it('invalidates each key on the query client', () => {
    const client = new QueryClient();
    const spy = vi.spyOn(client, 'invalidateQueries');

    applyInvalidations(client, event('assessment.updated', { id: 'x' }));

    expect(spy.mock.calls.map(([filters]) => filters?.queryKey)).toEqual([queryKeys.overview, queryKeys.assessments.all]);
  });
});

describe('LiveStreamProvider', () => {
  it('refetches the overview when a finding event arrives', async () => {
    const { api, stream } = renderRoute('/');
    await screen.findByText('v1.23.17');
    expect(api.callsTo('GET', '/api/v1/overview')).toHaveLength(1);

    stream.emit('finding.created', { id: 'f_new', severity: 'high' });

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/overview')).toHaveLength(2));
  });

  it('refetches everything after a reconnect, in case the replay buffer missed events', async () => {
    const { api, stream } = renderRoute('/nodes');
    await screen.findByRole('link', { name: 'cp-1' });
    const before = api.callsTo('GET', '/api/v1/nodes').length;

    stream.reconnected();

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/nodes').length).toBeGreaterThan(before));
  });

  it('starts the stream once for the whole app', async () => {
    const { stream } = renderRoute('/');
    await screen.findByText('v1.23.17');
    expect(stream.started).toBe(true);
  });
});
