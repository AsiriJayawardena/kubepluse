import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never, problem } from '../../test/api';
import { criticalFinding, imageChange, nodeLabelChange, ROLLOUT_ID } from '../../test/fixtures';
import { CRASH_INCIDENT_ID, S14_INCIDENT_ID, S15_INCIDENT_ID } from '../../test/incidentFixtures';
import { renderRoute } from '../../test/render';

function item(title: string | RegExp): HTMLElement {
  const li = screen.getByText(title).closest('li.kp-timeline__item');
  if (!(li instanceof HTMLElement)) throw new Error(`no timeline item ${String(title)}`);
  return li;
}

describe('TimelineView', () => {
  it('asks for changes and findings in the last 24 hours, people and unknown actors by default', async () => {
    const { api } = renderRoute('/timeline');
    await screen.findByText('Node cp-1: label node-role.kubernetes.io/master removed');

    const [call] = api.callsTo('GET', '/api/v1/timeline');
    expect(call?.searchParams.get('types')).toBe('change,finding,incident,remediation,detection,step,event');
    expect(call?.searchParams.get('actor')).toBe('user,unknown');
    const from = Date.parse(call?.searchParams.get('from') ?? '');
    expect(Date.now() - from).toBeGreaterThan(23.9 * 3_600_000);
    expect(api.callsTo('GET', '/api/v1/changes')[0]?.searchParams.get('actor')).toBe('user,unknown');
  });

  it('shows findings with their severity and a link to the evidence', async () => {
    renderRoute('/timeline');
    const title = await screen.findByRole('link', { name: /critical finding k8s-1.24-kubeadm-master-label-removed/ });
    expect(title).toHaveAttribute('href', `/findings/${criticalFinding.id}`);
    expect(within(item(/critical finding/)).getByText('Critical')).toBeInTheDocument();
  });

  it('shows each change with its actor and tool, and its diff on request', async () => {
    const { user } = renderRoute('/timeline');
    const change = await screen.findByText('Node cp-1: label node-role.kubernetes.io/master removed');
    const row = item('Node cp-1: label node-role.kubernetes.io/master removed');
    expect(within(row).getByText('user')).toBeInTheDocument();
    expect(within(row).getByText('kubectl-label')).toBeInTheDocument();
    expect(change).toBeInTheDocument();

    const toggle = within(row).getByRole('button', { name: 'Show details and diff' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await user.click(toggle);

    expect(within(row).getByRole('button', { name: 'Hide details and diff' })).toHaveAttribute('aria-expanded', 'true');
    expect(within(row).getByText(nodeLabelChange.summary[0] ?? '')).toBeInTheDocument();
    expect(within(row).getByText('remove /metadata/labels/node-role.kubernetes.io~1master')).toBeInTheDocument();
  });

  it('shows hidden values as changed without their value, and notes a redacted diff', async () => {
    const { user } = renderRoute('/timeline');
    await screen.findByText(/Deployment shop\/web: image web/);
    const row = item(/Deployment shop\/web: image web/);
    await user.click(within(row).getByRole('button', { name: 'Show details and diff' }));

    expect(within(row).getByText('registry.example/web:v1')).toBeInTheDocument();
    expect(within(row).getByText('registry.example/web:v2')).toBeInTheDocument();
    expect(within(row).getByText(/value changed \(hidden/)).toBeInTheDocument();
    expect(within(row).getByText(/can't be rolled back automatically/)).toBeInTheDocument();
  });

  it('fetches a change record that is not in the window page when it is opened', async () => {
    const { user, api } = renderRoute('/timeline', {
      api: { 'GET /api/v1/changes': { body: { items: [], next_cursor: null } } },
    });
    await screen.findByText(/Deployment shop\/web: image web/);
    const row = item(/Deployment shop\/web: image web/);
    await user.click(within(row).getByRole('button', { name: 'Show details and diff' }));

    // The fetched record fills in the tool, in the row and in the details.
    expect(await within(row).findAllByText('kubectl-set')).toHaveLength(2);
    expect(api.callsTo('GET', `/api/v1/changes/${imageChange.id}`)).toHaveLength(1);
  });

  it('filters by actor, type and window', async () => {
    const { user, api } = renderRoute('/timeline');
    await screen.findByText('Node cp-1: label node-role.kubernetes.io/master removed');

    await user.selectOptions(screen.getByLabelText('Changes by'), 'all');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/timeline').at(-1)?.searchParams.get('actor')).toBe('all'));

    await user.click(screen.getByRole('checkbox', { name: 'Findings' }));
    await user.click(screen.getByRole('checkbox', { name: 'Incidents' }));
    await user.click(screen.getByRole('checkbox', { name: 'Suggestions' }));
    await user.click(screen.getByRole('checkbox', { name: 'Detections' }));
    await user.click(screen.getByRole('checkbox', { name: 'Rollout steps' }));
    await user.click(screen.getByRole('checkbox', { name: 'Events' }));
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/timeline').at(-1)?.searchParams.get('types')).toBe('change'));

    await user.selectOptions(screen.getByLabelText('Time window'), '1');
    await waitFor(() => {
      const from = Date.parse(api.callsTo('GET', '/api/v1/timeline').at(-1)?.searchParams.get('from') ?? '');
      expect(Date.now() - from).toBeLessThan(1.1 * 3_600_000);
    });

    await user.click(screen.getByRole('checkbox', { name: 'Changes' }));
    expect(screen.getByText('Nothing selected')).toBeInTheDocument();
  });

  it('updates live when a change is recorded', async () => {
    const { api, stream } = renderRoute('/timeline');
    await screen.findByText('Node cp-1: label node-role.kubernetes.io/master removed');
    const before = api.callsTo('GET', '/api/v1/timeline').length;

    stream.emit('change.recorded', { id: 'c_new', object: 'apps/Deployment/shop/web', actor: 'user' });

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/timeline').length).toBeGreaterThan(before), { timeout: 3000 });
  });

  it('shows loading, empty and error states', async () => {
    const loading = renderRoute('/timeline', { api: { 'GET /api/v1/timeline': never } });
    expect(await screen.findByRole('status', { name: 'Loading the timeline' })).toBeInTheDocument();
    loading.unmount();

    const empty = renderRoute('/timeline', { api: { 'GET /api/v1/timeline': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('Nothing in this window')).toBeInTheDocument();
    empty.unmount();

    renderRoute('/timeline', { api: { 'GET /api/v1/timeline': problem(400, 'invalid-parameter', 'from is after to') } });
    expect(await screen.findByText('Could not load the timeline')).toBeInTheDocument();
  });
});

describe('TimelineView: remediation items', () => {
  it('shows a suggestion with a link that opens it on its finding', async () => {
    const { router, user } = renderRoute('/timeline', {
      api: {
        'GET /api/v1/timeline': {
          body: {
            items: [
              {
                ts: '2026-12-15T11:00:20Z',
                type: 'remediation',
                title: 'Suggestion for k8s-1.24-kubeadm-master-label-removed completed',
                ref: 's_done',
                object: 'crd.projectcalico.org/BGPPeer//peer-with-route-reflectors',
                actor: null,
                severity: null,
              },
            ],
            next_cursor: null,
          },
        },
      },
    });
    const link = await screen.findByRole('link', { name: 'Suggestion for k8s-1.24-kubeadm-master-label-removed completed' });
    expect(link).toHaveAttribute('href', '/remediations/s_done');
    expect(screen.getByRole('checkbox', { name: 'Suggestions' })).toBeChecked();
    await user.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/findings/${criticalFinding.id}`));
    expect(router.state.location.hash).toBe('#suggestion-s_done');
  });
});

describe('TimelineView: approved fixes', () => {
  it('shows a fix without a link, because it is no suggestion', async () => {
    renderRoute('/timeline', {
      api: {
        'GET /api/v1/timeline': {
          body: {
            items: [
              {
                ts: '2026-12-15T11:00:20Z',
                type: 'remediation',
                title: 'fix on Deployment shop/web: undone',
                ref: 'fx_3f1c9a0b7d2e4f11',
                object: 'apps/Deployment/shop/web',
                actor: null,
                severity: null,
              },
            ],
            next_cursor: null,
          },
        },
      },
    });
    expect(await screen.findByText('fix on Deployment shop/web: undone')).toBeInTheDocument();
    expect(screen.getByText('Fix')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /fix on Deployment/ })).not.toBeInTheDocument();
  });
});

describe('TimelineView: detection items', () => {
  it('shows a risk label and links to the node detections', async () => {
    renderRoute('/timeline', {
      api: {
        'GET /api/v1/timeline': {
          body: {
            items: [
              {
                ts: '2026-12-15T12:55:00Z',
                type: 'detection',
                title: 'holt-winters: worker probe_cross_node_success (risk 0.84)',
                ref: 'd_hw_1',
                object: 'cp-1',
                actor: null,
                severity: null,
              },
              {
                ts: '2026-12-15T12:40:00Z',
                type: 'detection',
                title: 'rules: cluster pending_pods (risk 0.45)',
                ref: 'd_c',
                object: null,
                actor: null,
                severity: null,
              },
            ],
            next_cursor: null,
          },
        },
      },
    });
    const link = await screen.findByRole('link', { name: 'holt-winters: worker probe_cross_node_success (risk 0.84)' });
    expect(link).toHaveAttribute('href', '/nodes/cp-1#detections');
    const row = link.closest('li')!;
    expect(within(row).getByText('High · 0.84')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Detections' })).toBeChecked();
    const cluster = screen.getByRole('link', { name: 'rules: cluster pending_pods (risk 0.45)' });
    expect(cluster).toHaveAttribute('href', '/detections');
    expect(within(cluster.closest('li')!).getByText('Low · 0.45')).toBeInTheDocument();
  });

  it('shows rollout steps linked to their rollout monitor and node', async () => {
    renderRoute('/timeline', {
      api: {
        'GET /api/v1/timeline': {
          body: {
            items: [
              {
                ts: '2026-12-15T12:50:00Z',
                type: 'step',
                title: 'node_drain worker-2 (rollout 1.23 to 1.24)',
                ref: 's_2b00000002',
                object: '/Node//worker-2',
                actor: null,
                severity: null,
                rollout_id: ROLLOUT_ID,
              },
            ],
            next_cursor: null,
          },
        },
      },
    });
    const link = await screen.findByRole('link', { name: 'node_drain worker-2 (rollout 1.23 to 1.24)' });
    expect(link).toHaveAttribute('href', `/rollouts/${ROLLOUT_ID}#steps`);
    const row = link.closest('li')!;
    expect(within(row).getByText('Rollout step')).toBeInTheDocument();
    expect(within(row).getByRole('link', { name: 'worker-2' })).toHaveAttribute('href', '/nodes/worker-2');
    expect(screen.getByRole('checkbox', { name: 'Rollout steps' })).toBeChecked();
  });

  it('refetches when a rollout updates, so new steps appear', async () => {
    const { api, stream } = renderRoute('/timeline');
    await screen.findByText('Node cp-1: label node-role.kubernetes.io/master removed');
    const before = api.callsTo('GET', '/api/v1/timeline').length;

    stream.emit('rollout.updated', { id: ROLLOUT_ID, phase: 'Watching' });

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/timeline').length).toBeGreaterThan(before), { timeout: 3000 });
  });
});

describe('TimelineView: incident items', () => {
  it('shows incidents opening, re-opening and resolving with their severity, each linked to the incident', async () => {
    renderRoute('/timeline');
    const opened = await screen.findByRole('link', { name: 'critical image_pull incident on Deployment shop/web' });
    expect(opened).toHaveAttribute('href', `/incidents/${S14_INCIDENT_ID}`);
    expect(within(opened.closest('li')!).getByText('Critical')).toBeInTheDocument();
    expect(within(opened.closest('li')!).getByText('Incident')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 're-opened: crash_loop incident on Deployment payments/api' })).toHaveAttribute(
      'href',
      `/incidents/${CRASH_INCIDENT_ID}`,
    );
    expect(screen.getByRole('link', { name: 'high node_down incident on Node worker-2' })).toHaveAttribute('href', `/incidents/${S15_INCIDENT_ID}`);
    expect(screen.getByRole('checkbox', { name: 'Incidents' })).toBeChecked();
  });

  it('refetches when an incident opens', async () => {
    const { api, stream } = renderRoute('/timeline');
    await screen.findByRole('link', { name: 'critical image_pull incident on Deployment shop/web' });
    const before = api.callsTo('GET', '/api/v1/timeline').length;
    stream.emit('incident.opened', { id: 'i_00000000000000ff', entity_kind: 'workload', entity: 'apps/Deployment/shop/cart', type: 'oom', severity: 'low' });
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/timeline').length).toBeGreaterThan(before), { timeout: 3000 });
  });
});
