import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never, problem } from '../../test/api';
import { INCIDENTS, INCIDENTS_WITH_MAINTENANCE } from '../../test/fixtures';
import { CRASH_INCIDENT_ID, incidentRoutes, MAINTENANCE_INCIDENT_ID, S14_INCIDENT_ID, S15_INCIDENT_ID } from '../../test/incidentFixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';

const region = (name: string) => screen.findByRole('region', { name });
const S14_LINK = 'Image pull failure: Deployment shop/web';

/** The incident links of a list, in order. */
function incidentLinks(container: HTMLElement): string[] {
  return within(container)
    .getAllByRole('link')
    .filter((a) => a.getAttribute('href')?.startsWith('/incidents/'))
    .map((a) => a.textContent ?? '');
}

describe('IncidentsView: lists', () => {
  it('lists open incidents first, newest opened first, then resolved ones, and the nav entry is built', async () => {
    const { api } = renderRoute('/incidents');
    const open = await region('Open');
    await within(open).findByRole('link', { name: S14_LINK });
    expect(incidentLinks(open)).toEqual(['Node down: Node worker-2', S14_LINK, 'Crash loop: Deployment payments/api']);
    const resolved = await region('Resolved');
    expect(await within(resolved).findByRole('link', { name: 'Out of memory: StatefulSet data/cache' })).toHaveAttribute(
      'href',
      '/incidents/i_d0e5011a2b3c4d5e',
    );

    const states = api.callsTo('GET', '/api/v1/incidents').map((u) => u.searchParams.get('state'));
    expect(states).toEqual(expect.arrayContaining(['open', 'resolved']));
    const nav = screen.getByRole('navigation', { name: 'Side navigation' });
    expect(within(nav).getByRole('link', { name: 'Incidents' })).toHaveAttribute('aria-current', 'page');
    expect(within(nav).getByRole('link', { name: 'Incidents' })).not.toHaveAccessibleDescription(/Not built yet/);
  });

  it('shows severity, likely cause, the rule-based confidence, timing, affected and the rollout tag', async () => {
    renderRoute('/incidents');
    const open = await region('Open');
    const s14 = (await within(open).findByRole('link', { name: S14_LINK })).closest('tr')!;
    expect(within(s14).getByText('Critical')).toBeInTheDocument();
    expect(within(s14).getByText(/The image or tag doesn't exist: registry\.example\/web:v2/)).toBeInTheDocument();
    expect(within(s14).getByText('0.90')).toBeInTheDocument();
    expect(within(s14).getByText('rule-based')).toBeInTheDocument();
    expect(within(s14).getByText('3 pods on 2 nodes')).toBeInTheDocument();
    expect(within(s14).queryByText('During rollout')).toBeNull();

    const crash = within(open).getByRole('link', { name: 'Crash loop: Deployment payments/api' }).closest('tr')!;
    expect(within(crash).getByText('High')).toBeInTheDocument();
    expect(within(crash).getByText('During rollout')).toBeInTheDocument();
    expect(within(crash).getByText(/re-opened/)).toBeInTheDocument();
    expect(within(crash).getByRole('link', { name: 'Crash loop: Deployment payments/api' })).toHaveAttribute('href', `/incidents/${CRASH_INCIDENT_ID}`);
  });

  it('shows cards on small screens, with the filters behind a disclosure', async () => {
    setViewportWidth(360);
    renderRoute('/incidents');
    const open = await region('Open');
    await within(open).findByRole('link', { name: S14_LINK });
    expect(open.querySelector('table')).toBeNull();
    expect(open.querySelector('.kp-table--cards')).not.toBeNull();
    expect(screen.getByRole('button', { name: 'Filters' })).toHaveAttribute('aria-expanded', 'false');
  });
});

describe('IncidentsView: filters and paging', () => {
  it('filters on the server and keeps the filters in the URL', async () => {
    const { api, user, router } = renderRoute('/incidents');
    await within(await region('Open')).findByRole('link', { name: S14_LINK });
    const last = () => api.callsTo('GET', '/api/v1/incidents').at(-1)!.searchParams;

    await user.selectOptions(screen.getByLabelText('Type'), 'image_pull');
    await waitFor(() => expect(last().get('type')).toBe('image_pull'));
    expect(router.state.location.search).toContain('type=image_pull');

    await user.selectOptions(screen.getByLabelText('Severity'), 'high');
    await waitFor(() => expect(last().get('severity')).toBe('critical,high'));

    await user.selectOptions(screen.getByLabelText('Entity'), 'workload');
    await waitFor(() => expect(last().get('entity_kind')).toBe('workload'));

    await user.selectOptions(screen.getByLabelText('Namespace'), 'shop');
    await waitFor(() => expect(last().get('namespace')).toBe('shop'));
    const open = await region('Open');
    await waitFor(() => expect(incidentLinks(open)).toEqual([S14_LINK]));

    // "No namespace" sends `namespace=` (empty): nodes and the cluster.
    await user.selectOptions(screen.getByLabelText('Entity'), 'all');
    await user.selectOptions(screen.getByLabelText('Type'), 'all');
    await user.selectOptions(screen.getByLabelText('Namespace'), '(none)');
    await waitFor(() => expect(last().get('namespace')).toBe(''));
    expect(last().has('namespace')).toBe(true);
    await waitFor(() => expect(incidentLinks(open)).toEqual(['Node down: Node worker-2']));
  });

  it('shows one list with a state column for All', async () => {
    const { user, api } = renderRoute('/incidents');
    await region('Open');
    await user.selectOptions(screen.getByLabelText('State'), 'all');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/incidents').at(-1)?.searchParams.get('state')).toBe('all'));
    const table = await screen.findByRole('table', { name: 'Incidents' });
    expect(within(table).getByRole('columnheader', { name: /State/ })).toBeInTheDocument();
    expect(await within(table).findByText('Resolved')).toBeInTheDocument();
    expect(within(table).getByText('Open, re-opened')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Resolved' })).toBeNull();
  });

  it('opens a filtered list from a link (the overview tile)', async () => {
    const { api } = renderRoute('/incidents?state=open&severity=critical');
    const table = await screen.findByRole('table', { name: 'Incidents' });
    await waitFor(() => expect(incidentLinks(table)).toEqual([S14_LINK]));
    const params = api.callsTo('GET', '/api/v1/incidents').at(-1)!.searchParams;
    expect(params.get('state')).toBe('open');
    expect(params.get('severity')).toBe('critical');
    expect(screen.getByLabelText('Severity')).toHaveValue('critical');
    expect(screen.getByLabelText('State')).toHaveValue('open');
  });

  it('loads older incidents with the cursor', async () => {
    const [first, second] = INCIDENTS.summaries;
    const { api, user } = renderRoute('/incidents?state=all', {
      api: {
        'GET /api/v1/incidents': ({ query }) =>
          query.get('cursor') === 'p2' ? { body: { items: [second], next_cursor: null } } : { body: { items: [first], next_cursor: 'p2' } },
      },
    });
    const table = await screen.findByRole('table', { name: 'Incidents' });
    await waitFor(() => expect(incidentLinks(table)).toHaveLength(1));
    await user.click(screen.getByRole('button', { name: 'Load older incidents' }));
    await waitFor(() => expect(incidentLinks(screen.getByRole('table', { name: 'Incidents' }))).toHaveLength(2));
    expect(api.callsTo('GET', '/api/v1/incidents').at(-1)?.searchParams.get('cursor')).toBe('p2');
    expect(screen.queryByRole('button', { name: 'Load older incidents' })).toBeNull();
  });
});

describe('IncidentsView: states', () => {
  it('shows skeletons, then empty states that say what opens an incident', async () => {
    const loading = renderRoute('/incidents', { api: { 'GET /api/v1/incidents': never } });
    expect(await screen.findByRole('status', { name: 'Loading open incidents' })).toBeInTheDocument();
    loading.unmount();

    renderRoute('/incidents', { api: { 'GET /api/v1/incidents': { body: { items: [], next_cursor: null } } } });
    const open = await region('Open');
    expect(await within(open).findByText('No open incidents')).toBeInTheDocument();
    expect(within(open).getByText(/KubePulse opens an incident when pods or a node keep failing/)).toBeInTheDocument();
    expect(within(await region('Resolved')).getByText('No resolved incidents')).toBeInTheDocument();
  });

  it('shows an error notice when core refuses the filters', async () => {
    renderRoute('/incidents', { api: { 'GET /api/v1/incidents': problem(400, 'invalid-parameter', 'unknown filter value') } });
    expect(await screen.findByText('Could not load open incidents')).toBeInTheDocument();
    expect(screen.getAllByText(/400: unknown filter value/).length).toBeGreaterThan(0);
  });
});

describe('IncidentsView: live updates', () => {
  it('refetches on incident.* and raises a toast with a link to a new critical incident', async () => {
    const { api, stream, user, router } = renderRoute('/incidents');
    await within(await region('Open')).findByRole('link', { name: S14_LINK });
    const before = api.callsTo('GET', '/api/v1/incidents').length;
    stream.emit('incident.opened', {
      id: S14_INCIDENT_ID,
      entity_kind: 'workload',
      entity: 'apps/Deployment/shop/web',
      type: 'image_pull',
      severity: 'critical',
      opened_at: '2026-12-15T12:40:00Z',
      reopened: false,
    });
    const toasts = await screen.findByRole('region', { name: 'Notifications' });
    const alert = within(toasts).getByRole('alert');
    expect(alert).toHaveTextContent('Critical incident: Image pull failure on Deployment shop/web');
    expect(alert).toHaveClass('kp-notice', 'kp-notice--error', 'kp-toast');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/incidents').length).toBeGreaterThan(before), { timeout: 3000 });

    await user.click(within(alert).getByRole('button', { name: 'View incident' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/incidents/${S14_INCIDENT_ID}`));
  });

  it('keeps a low incident in the history only, and a resolve too', async () => {
    const { stream, notifications } = renderRoute('/incidents');
    await region('Open');
    stream.emit('incident.opened', { id: S15_INCIDENT_ID, entity_kind: 'node', entity: '/Node//worker-2', type: 'node_pressure', severity: 'low' });
    stream.emit('incident.resolved', { id: S15_INCIDENT_ID, entity_kind: 'node', entity: '/Node//worker-2', type: 'node_pressure', severity: 'low' });
    await waitFor(() => expect(notifications.getState().history).toHaveLength(2));
    expect(notifications.getState().history.map((n) => n.kind)).toEqual(['info', 'warning']);
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
  });
});

describe('IncidentsView: planned maintenance', () => {
  const withMaintenance = incidentRoutes(() => INCIDENTS_WITH_MAINTENANCE);
  const MAINT_LINK = 'Node down: Node worker-1';

  it('tags an incident that started during planned maintenance, with its lowered severity', async () => {
    renderRoute('/incidents', { api: withMaintenance });
    const open = await region('Open');
    const row = (await within(open).findByRole('link', { name: MAINT_LINK })).closest('tr')!;
    expect(within(row).getByText('Planned maintenance')).toBeInTheDocument();
    expect(within(row).getByText('Medium')).toBeInTheDocument();
    expect(within(row).getByText(/\(during planned maintenance on worker-1\)/)).toBeInTheDocument();
    expect(within(row).getByRole('link', { name: MAINT_LINK })).toHaveAttribute('href', `/incidents/${MAINTENANCE_INCIDENT_ID}`);
    // Untagged incidents carry no such tag.
    const s14 = within(open).getByRole('link', { name: S14_LINK }).closest('tr')!;
    expect(within(s14).queryByText('Planned maintenance')).toBeNull();
  });

  it('filters with Maintenance: only, exclude and all, in the URL', async () => {
    const { api, user, router } = renderRoute('/incidents', { api: withMaintenance });
    const open = await region('Open');
    await within(open).findByRole('link', { name: MAINT_LINK });
    const last = () => api.callsTo('GET', '/api/v1/incidents').at(-1)!.searchParams;
    expect(last().has('maintenance')).toBe(false);

    await user.selectOptions(screen.getByLabelText('Maintenance'), 'true');
    await waitFor(() => expect(last().get('maintenance')).toBe('true'));
    expect(router.state.location.search).toContain('maintenance=true');
    await waitFor(() => expect(incidentLinks(open)).toEqual([MAINT_LINK]));

    await user.selectOptions(screen.getByLabelText('Maintenance'), 'false');
    await waitFor(() => expect(last().get('maintenance')).toBe('false'));
    await waitFor(() => expect(incidentLinks(open)).not.toContain(MAINT_LINK));

    await user.selectOptions(screen.getByLabelText('Maintenance'), 'all');
    // The unfiltered list is cached, so it may not be fetched again: the URL and the rows show it.
    await waitFor(() => expect(incidentLinks(open)).toContain(MAINT_LINK));
    expect(router.state.location.search).not.toContain('maintenance');
  });

  it('opens a link with the filter set', async () => {
    const { api } = renderRoute('/incidents?maintenance=false', { api: withMaintenance });
    await region('Open');
    expect(screen.getByLabelText('Maintenance')).toHaveValue('false');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/incidents').at(-1)?.searchParams.get('maintenance')).toBe('false'));
  });
});
