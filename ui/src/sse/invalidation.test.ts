import { QueryClient } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { queryKeys } from '../api/queryKeys';
import { renderRoute } from '../test/render';
import { applyInvalidations, createInvalidationBatcher, INVALIDATION_DELAY_MS, invalidationsFor } from './invalidation';
import type { StreamEvent } from './stream';

const event = (type: string, data: unknown = {}): StreamEvent => ({ type, data, id: '1' });

// One row per rule in the dashboard-ui skill, "Data and state".
const RULES: readonly [string, unknown, readonly (readonly unknown[])[]][] = [
  [
    'finding.created',
    { id: 'f_1', severity: 'critical' },
    [queryKeys.overview, queryKeys.findings.all, queryKeys.assessments.all, queryKeys.nodes.all, queryKeys.workloads.all, queryKeys.timeline.all, queryKeys.map.all],
  ],
  [
    'finding.resolved',
    { id: 'f_1' },
    [queryKeys.overview, queryKeys.findings.all, queryKeys.assessments.all, queryKeys.nodes.all, queryKeys.workloads.all, queryKeys.timeline.all, queryKeys.map.all],
  ],
  ['assessment.updated', { id: 'to-1-24', phase: 'Completed' }, [queryKeys.overview, queryKeys.assessments.all]],
  [
    'change.recorded',
    { id: 'c_1', object: 'apps/Deployment/shop/web' },
    [queryKeys.timeline.all, queryKeys.changes.all, queryKeys.workloads.all],
  ],
  [
    'change.recorded',
    { id: 'c_2', object: '/Node//cp-1' },
    [queryKeys.timeline.all, queryKeys.changes.all, queryKeys.workloads.all, queryKeys.nodes.list(), queryKeys.nodes.detail('cp-1')],
  ],
  ['agent.silent', { node: 'worker-1' }, [queryKeys.overview, queryKeys.nodes.list(), queryKeys.nodes.detail('worker-1')]],
  ['agent.recovered', { node: 'worker-1' }, [queryKeys.overview, queryKeys.nodes.list(), queryKeys.nodes.detail('worker-1')]],
  ['agent.silent', 'not an object', [queryKeys.overview, queryKeys.nodes.all]],
  ['rollout.updated', {}, [queryKeys.overview, queryKeys.rollouts.all, queryKeys.timeline.all, queryKeys.map.all]],
  ['recommendation.changed', {}, [queryKeys.overview, queryKeys.rollouts.all, queryKeys.map.all]],
  ['incident.opened', { id: 'i_0123456789abcdef' }, [queryKeys.overview, queryKeys.incidents.all, queryKeys.workloads.all, queryKeys.timeline.all, queryKeys.map.all]],
  ['incident.updated', { id: 'i_0123456789abcdef' }, [queryKeys.overview, queryKeys.incidents.all, queryKeys.workloads.all, queryKeys.timeline.all, queryKeys.map.all]],
  ['incident.resolved', { id: 'i_0123456789abcdef' }, [queryKeys.overview, queryKeys.incidents.all, queryKeys.workloads.all, queryKeys.timeline.all, queryKeys.map.all]],
  [
    'analysis.updated',
    { id: 'a_51400a1b2c3d4e5f', incident_id: 'i_a14e1d2c3b4f5061', state: 'completed', outcome: 'ok' },
    [queryKeys.overview, queryKeys.incidents.all, queryKeys.analyses.detail('a_51400a1b2c3d4e5f')],
  ],
  ['analysis.updated', {}, [queryKeys.overview, queryKeys.incidents.all, queryKeys.analyses.all]],
  [
    'detection.created',
    { id: 'd_1', entity_kind: 'node', entity: 'cp-1', risk: 0.8, rollout_id: null },
    [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.list(), queryKeys.nodes.detail('cp-1')],
  ],
  [
    'detection.created',
    { id: 'd_3', entity_kind: 'node', entity: 'cp-1', risk: 0.8, rollout_id: 'r_7d1e' },
    [
      queryKeys.detections.all,
      queryKeys.rollouts.detectionsOf('r_7d1e'),
      queryKeys.overview,
      queryKeys.timeline.all,
      queryKeys.nodes.list(),
      queryKeys.nodes.detail('cp-1'),
    ],
  ],
  [
    'detection.created',
    { id: 'd_2', entity_kind: 'cluster', entity: 'cluster', risk: 0.7 },
    [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.all],
  ],
  ['detection.created', {}, [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.all]],
  ['remediation.updated', {}, [queryKeys.remediations.all, queryKeys.findings.all]],
  ['settings.changed', { keys: ['remediation.mode'], pending_restart: [] }, [queryKeys.settings, queryKeys.about, queryKeys.fixes.policy()]],
  ['fix.updated', { id: 'fx_1', state: 'verifying' }, [queryKeys.overview, queryKeys.fixes.all, queryKeys.timeline.all]],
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

describe('detection.created and rollout detection lists', () => {
  it('invalidates only the named rollout, and none when rollout_id is null or missing', () => {
    const of = (data: unknown) => invalidationsFor({ type: 'detection.created', id: '1', data });
    const detections = (keys: readonly (readonly unknown[])[]) => keys.filter((k) => k[0] === 'rollouts' && k[1] === 'detections');
    expect(detections(of({ rollout_id: 'r_a' }))).toEqual([queryKeys.rollouts.detectionsOf('r_a')]);
    expect(detections(of({ rollout_id: null }))).toEqual([]);
    expect(detections(of({}))).toEqual([]);
    // The prefix matches that rollout's filtered lists, not another rollout's.
    const prefix = queryKeys.rollouts.detectionsOf('r_a');
    expect(queryKeys.rollouts.detections('r_a', { mode: 'step' }).slice(0, prefix.length)).toEqual([...prefix]);
    expect(queryKeys.rollouts.detections('r_b', {}).slice(0, prefix.length)).not.toEqual([...prefix]);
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

describe('createInvalidationBatcher', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function keysOf(spy: { mock: { calls: unknown[][] } }): unknown[] {
    return spy.mock.calls.map(([filters]) => (filters as { queryKey: unknown }).queryKey);
  }

  it('turns a burst of detections into one invalidation per key', () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const spy = vi.spyOn(client, 'invalidateQueries');
    const batcher = createInvalidationBatcher(client);

    for (let i = 0; i < 20; i += 1) {
      batcher.push(event('detection.created', { id: `d_${i}`, entity_kind: 'cluster', entity: 'cluster', risk: 0.8 }));
      vi.advanceTimersByTime(20);
    }
    expect(spy).not.toHaveBeenCalled();

    vi.advanceTimersByTime(INVALIDATION_DELAY_MS);

    expect(keysOf(spy)).toEqual([queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, queryKeys.nodes.all]);
  });

  it('invalidates distinct keys independently and again after the window', () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const spy = vi.spyOn(client, 'invalidateQueries');
    const batcher = createInvalidationBatcher(client);

    batcher.push(event('detection.created', { entity_kind: 'node', entity: 'cp-1' }));
    batcher.push(event('detection.created', { entity_kind: 'node', entity: 'worker-1' }));
    vi.advanceTimersByTime(INVALIDATION_DELAY_MS);
    // detections, overview, timeline once each, plus the nodes list and each node's detail.
    expect(keysOf(spy)).toEqual([
      queryKeys.detections.all,
      queryKeys.overview,
      queryKeys.timeline.all,
      queryKeys.nodes.list(),
      queryKeys.nodes.detail('cp-1'),
      queryKeys.nodes.detail('worker-1'),
    ]);

    batcher.push(event('assessment.updated'));
    vi.advanceTimersByTime(INVALIDATION_DELAY_MS);
    expect(spy).toHaveBeenCalledTimes(8);
  });

  it('is not postponed by a steady stream, never touches series, and cancel drops pending work', () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const spy = vi.spyOn(client, 'invalidateQueries');
    const batcher = createInvalidationBatcher(client);

    for (let i = 0; i < 10; i += 1) {
      batcher.push(event('assessment.updated'));
      vi.advanceTimersByTime(INVALIDATION_DELAY_MS / 5);
    }
    // Two seconds of events, a window every second: refetched at least once while still streaming.
    expect(spy.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(keysOf(spy).some((k) => (k as string[])[0] === 'series')).toBe(false);

    spy.mockClear();
    batcher.push(event('assessment.updated'));
    batcher.cancel();
    vi.advanceTimersByTime(INVALIDATION_DELAY_MS * 2);
    expect(spy).not.toHaveBeenCalled();
  });
});

describe('LiveStreamProvider', () => {
  it('refetches the overview when a finding event arrives, after the coalescing window', async () => {
    const { api, stream } = renderRoute('/');
    await screen.findByText('v1.23.17');
    expect(api.callsTo('GET', '/api/v1/overview')).toHaveLength(1);

    stream.emit('finding.created', { id: 'f_new', severity: 'high' });

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/overview')).toHaveLength(2), { timeout: 3000 });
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
