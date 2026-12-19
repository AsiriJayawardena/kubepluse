import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never, problem } from '../../test/api';
import {
  NODE_NOT_READY_EVENT_ID,
  NODE_REGISTERED_EVENT_ID,
  S14_BACKOFF_EVENT_ID,
  S14_FAILED_EVENT_ID,
  eventRoutes,
} from '../../test/eventFixtures';
import { INCIDENTS } from '../../test/fixtures';
import { S14_INCIDENT_ID } from '../../test/incidentFixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { aboutWorkload, eventSentence, warningsFirst } from './eventModel';
import { RECENT_EVENTS_SHOWN } from './RecentEvents';

const section = (name: string) => screen.findByRole('region', { name });

function timelineItem(title: string | RegExp): HTMLElement {
  const li = screen.getByText(title).closest('li.kp-timeline__item');
  if (!(li instanceof HTMLElement)) throw new Error(`no timeline item ${String(title)}`);
  return li;
}

describe('eventModel', () => {
  it('reads an Event as "reason (n times), note"', () => {
    expect(eventSentence({ reason: 'BackOff', count: 9, note: 'Back-off pulling image' })).toBe('BackOff (9 times), Back-off pulling image');
    expect(eventSentence({ reason: 'NodeNotReady', count: 1, note: '' })).toBe('NodeNotReady');
  });

  it('matches a workload by its own key and by pods, ReplicaSets and Jobs named after it, in its namespace only', () => {
    const web = { namespace: 'shop', kind: 'Deployment', name: 'web' };
    expect(aboutWorkload({ regarding: 'apps/Deployment/shop/web' }, web)).toBe(true);
    expect(aboutWorkload({ regarding: '/Pod/shop/web-7d9f8c6b5-abcde' }, web)).toBe(true);
    expect(aboutWorkload({ regarding: 'apps/ReplicaSet/shop/web-7d9f8c6b5' }, web)).toBe(true);
    expect(aboutWorkload({ regarding: '/Pod/shop/webhook-1' }, web)).toBe(false);
    expect(aboutWorkload({ regarding: '/Pod/other/web-7d9f8c6b5-abcde' }, web)).toBe(false);
    expect(aboutWorkload({ regarding: '/Node//web-1' }, web)).toBe(false);
  });

  it('puts Warnings first and keeps each group in order', () => {
    const rows = [
      { id: 'a', type: 'Normal' },
      { id: 'b', type: 'Warning' },
      { id: 'c', type: 'Normal' },
      { id: 'd', type: 'Warning' },
    ] as Parameters<typeof warningsFirst>[0];
    expect(warningsFirst(rows).map((e) => e.id)).toEqual(['b', 'd', 'a', 'c']);
  });
});

describe('Timeline: Events', () => {
  it('asks for the event type with the others, and shows a Warning row with its count, controller and object link', async () => {
    const { api } = renderRoute('/timeline');
    const title = await screen.findByText(/^NodeNotReady on Node worker-2: Node worker-2 status is now: NodeNotReady$/);
    expect(api.callsTo('GET', '/api/v1/timeline')[0]?.searchParams.get('types')).toContain('event');

    const row = timelineItem(title.textContent ?? '');
    expect(within(row).getByText('Event')).toBeInTheDocument();
    expect(within(row).getByText('Warning')).toBeInTheDocument();
    expect(within(row).getByRole('link', { name: /NodeNotReady on Node worker-2/ })).toHaveAttribute('href', '/nodes/worker-2');
    // Count and controller come from the window's stored Events.
    await waitFor(() => expect(within(row).getByText('once')).toBeInTheDocument());
    expect(within(row).getByText('node-controller')).toBeInTheDocument();
    expect(api.callsTo('GET', '/api/v1/events')[0]?.searchParams.get('type')).toBe('Warning');
  });

  it('shows the count in core\'s title for a recurring Event, and a pod Event as plain text', async () => {
    renderRoute('/timeline');
    const title = await screen.findByText(/^BackOff on Pod shop\/web-7d9f8c6b5-klmno: Back-off pulling image .* \(9 times\)$/);
    const row = timelineItem(title.textContent ?? '');
    expect(within(row).queryByRole('link', { name: /BackOff on Pod/ })).toBeNull();
    expect(await within(row).findByText('9 times')).toBeInTheDocument();
    expect(within(row).getByText('kubelet')).toBeInTheDocument();
  });

  it('shows no Normal Events, and the Events filter removes the rows', async () => {
    const { user, api } = renderRoute('/timeline');
    await screen.findByText(/^NodeNotReady on Node worker-2/);
    expect(screen.queryByText(/RegisteredNode/)).toBeNull();

    await user.click(screen.getByRole('checkbox', { name: 'Events' }));
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/timeline').at(-1)?.searchParams.get('types')).not.toContain('event'));
    await waitFor(() => expect(screen.queryByText(/^NodeNotReady on Node worker-2/)).toBeNull());
  });

  it('keeps the rows when the Events window fails to load', async () => {
    renderRoute('/timeline', { api: { 'GET /api/v1/events': problem(500, null, 'store unavailable') } });
    const title = await screen.findByText(/^NodeNotReady on Node worker-2/);
    const row = timelineItem(title.textContent ?? '');
    expect(within(row).queryByText('once')).toBeNull();
  });
});

describe('Incident detail: Event triggers', () => {
  it('resolves an event trigger into reason, count and note, with type, object and first and last seen', async () => {
    const { api } = renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    const timeline = await section('Timeline');
    const failed = await within(timeline).findByText(/^Failed \(4 times\), Failed to pull image "registry\.example\/web:v2"/);
    const item = failed.closest('li') as HTMLElement;
    expect(within(item).getByText('Event')).toBeInTheDocument();
    expect(within(item).getByText(/first seen/)).toBeInTheDocument();
    expect(within(item).getByText(/reported by kubelet/)).toBeInTheDocument();
    expect(within(timeline).getByText(/^BackOff \(9 times\), Back-off pulling image/)).toBeInTheDocument();
    expect(api.callsTo('GET', `/api/v1/events/${S14_FAILED_EVENT_ID}`)).toHaveLength(1);
    expect(api.callsTo('GET', `/api/v1/events/${S14_BACKOFF_EVENT_ID}`)).toHaveLength(1);
  });

  it('says in words that an Event was removed by retention (404), keeping the rest of the incident', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`, {
      api: { [`GET /api/v1/events/${S14_FAILED_EVENT_ID}`]: problem(404, 'not-found', 'event not found', 'Not Found') },
    });
    const timeline = await section('Timeline');
    expect(await within(timeline).findByText(/no longer stored \(removed by retention\)/)).toBeInTheDocument();
    expect(within(timeline).getByText(S14_FAILED_EVENT_ID)).toBeInTheDocument();
    // The other Event, the pod signals and the incident itself are unaffected.
    expect(await within(timeline).findByText(/^BackOff \(9 times\)/)).toBeInTheDocument();
    expect(screen.queryByText('Could not load this incident')).toBeNull();
    expect(within(timeline).queryByRole('alert')).toBeNull();
  });

  it('shows a plain line with the problem detail for any other failure', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`, {
      api: { [`GET /api/v1/events/${S14_BACKOFF_EVENT_ID}`]: problem(500, null, 'store unavailable', 'Internal Server Error') },
    });
    const timeline = await section('Timeline');
    expect(await within(timeline).findByText(/could not load this Event \(500: store unavailable\)/)).toBeInTheDocument();
  });

  it('shows the Event id while the Event loads', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`, { api: { [`GET /api/v1/events/${S14_FAILED_EVENT_ID}`]: never } });
    const timeline = await section('Timeline');
    expect(await within(timeline).findByText(S14_FAILED_EVENT_ID)).toBeInTheDocument();
  });
});

describe('Node detail: Recent events', () => {
  it('asks for the node\'s own key, Warning first, and shows type, reason, message, count and controller', async () => {
    const { api } = renderRoute('/nodes/worker-2');
    const events = await section('Recent events');
    const table = await within(events).findByRole('table', { name: 'Recent events: this node\'s events' });
    expect(within(table).getByText('NodeNotReady')).toBeInTheDocument();
    expect(within(table).getByText('Node worker-2 status is now: NodeNotReady')).toBeInTheDocument();
    expect(within(table).getByText('node-controller')).toBeInTheDocument();
    expect(within(table).getByText('Warning')).toBeInTheDocument();

    const calls = api.callsTo('GET', '/api/v1/events');
    expect(calls.map((c) => c.searchParams.get('object'))).toEqual(['/Node//worker-2', '/Node//worker-2']);
    expect(calls.map((c) => c.searchParams.get('type')).sort()).toEqual(['Normal', 'Warning']);
  });

  it('lists Warning rows before Normal rows', async () => {
    renderRoute('/nodes/cp-1', {
      api: eventRoutes(() => [
        { ...INCIDENTS.events.find((e) => e.id === NODE_REGISTERED_EVENT_ID)!, ts: '2026-12-15T12:59:00Z' },
        { ...INCIDENTS.events.find((e) => e.id === NODE_NOT_READY_EVENT_ID)!, regarding: '/Node//cp-1', ts: '2026-12-15T10:00:00Z' },
      ]),
    });
    const events = await section('Recent events');
    await within(events).findByText('NodeNotReady');
    const rows = within(events).getAllByRole('row');
    const text = rows.map((r) => r.textContent ?? '');
    expect(text.findIndex((t) => t.includes('NodeNotReady'))).toBeLessThan(text.findIndex((t) => t.includes('RegisteredNode')));
    expect(text.findIndex((t) => t.includes('NodeNotReady'))).toBeGreaterThan(0);
  });

  it('shows an empty state when the node has no stored Events', async () => {
    renderRoute('/nodes/worker-1');
    const events = await section('Recent events');
    expect(await within(events).findByText('No events stored')).toBeInTheDocument();
  });

  it('shows a loading state, then an error notice when the Events cannot be loaded', async () => {
    const loading = renderRoute('/nodes/worker-2', { api: { 'GET /api/v1/events': never } });
    await section('Recent events');
    expect(await screen.findByRole('status', { name: 'Loading this node\'s events' })).toBeInTheDocument();
    loading.unmount();

    renderRoute('/nodes/worker-2', { api: { 'GET /api/v1/events': problem(500, null, 'events store unavailable') } });
    const events = await section('Recent events');
    expect(await within(events).findByText('Could not load this node\'s events')).toBeInTheDocument();
    expect(within(events).getAllByText(/events store unavailable/).length).toBeGreaterThan(0);
    // The rest of the node page is unaffected.
    expect(screen.getByRole('heading', { level: 1, name: 'worker-2' })).toBeInTheDocument();
  });

  it('shows the last data with a stale warning when a refresh fails', async () => {
    const { queryClient, api } = renderRoute('/nodes/worker-2');
    const events = await section('Recent events');
    await within(events).findByText('NodeNotReady');
    api.use({ 'GET /api/v1/events': problem(500, null, 'events store unavailable') });
    await queryClient.refetchQueries({ queryKey: ['events'] });
    expect(await within(events).findByText('Showing stale data')).toBeInTheDocument();
    expect(within(events).getByText('NodeNotReady')).toBeInTheDocument();
  });

  it('keeps eight rows until "Show all events", then loads the rest in place', async () => {
    const base = INCIDENTS.events.find((e) => e.id === NODE_NOT_READY_EVENT_ID)!;
    const many = Array.from({ length: RECENT_EVENTS_SHOWN + 5 }, (_, i) => ({
      ...base,
      id: `e_${String(i).padStart(16, '0')}`,
      reason: `Reason${String(i).padStart(2, '0')}`,
      regarding: '/Node//worker-2',
      ts: `2026-12-15T12:${String(59 - i).padStart(2, '0')}:00Z`,
    }));
    const { user } = renderRoute('/nodes/worker-2', { api: eventRoutes(() => many) });
    const events = await section('Recent events');
    await within(events).findByText('Reason00');
    expect(within(events).getAllByRole('row')).toHaveLength(RECENT_EVENTS_SHOWN + 1);

    await user.click(within(events).getByRole('button', { name: 'Show all events' }));
    expect(await within(events).findByText('Reason12')).toBeInTheDocument();
    expect(within(events).getAllByRole('row')).toHaveLength(RECENT_EVENTS_SHOWN + 5 + 1);
    expect(within(events).queryByRole('button', { name: 'Show all events' })).toBeNull();
  });

  it('lays the events out as cards at 360 px', async () => {
    setViewportWidth(360);
    renderRoute('/nodes/worker-2');
    const events = await section('Recent events');
    const list = await within(events).findByRole('list', { name: 'Recent events: this node\'s events' });
    expect(within(list).getAllByRole('listitem').length).toBeGreaterThan(0);
    expect(within(events).queryByRole('table')).toBeNull();
    expect(within(list).getByText('NodeNotReady')).toBeInTheDocument();
  });
});

describe('Workload detail: Recent events', () => {
  it('asks for the namespace, and keeps the workload\'s own pods and the other namespaces\' out', async () => {
    const { api } = renderRoute('/workloads/shop/Deployment/web');
    const events = await section('Recent events');
    await within(events).findByText('BackOff');
    expect(within(events).getByText('Failed')).toBeInTheDocument();
    expect(within(events).getByText(/Core records no owner for an Event/)).toBeInTheDocument();
    // FailedScheduling is about shop/batch, Unhealthy about payments/api: not this workload.
    expect(within(events).queryByText('FailedScheduling')).toBeNull();
    expect(within(events).queryByText('Unhealthy')).toBeNull();
    expect(api.callsTo('GET', '/api/v1/events').every((c) => c.searchParams.get('namespace') === 'shop')).toBe(true);
  });
});
