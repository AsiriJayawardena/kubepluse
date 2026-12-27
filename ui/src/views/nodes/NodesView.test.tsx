import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never, problem } from '../../test/api';
import { S15_INCIDENT_ID } from '../../test/incidentFixtures';
import { renderRoute } from '../../test/render';

function row(name: string): HTMLElement {
  const link = screen.getByRole('link', { name });
  const tr = link.closest('tr');
  if (!tr) throw new Error(`no row for ${name}`);
  return tr;
}

describe('NodesView', () => {
  it('shows a table skeleton while loading', async () => {
    renderRoute('/nodes', { api: { 'GET /api/v1/nodes': never } });
    expect(await screen.findByRole('status', { name: 'Loading nodes' })).toBeInTheDocument();
  });

  it('lists nodes with readiness, scheduling, agent, probe health and upgrade window', async () => {
    renderRoute('/nodes');
    await screen.findByRole('table', { name: 'Nodes' });

    const cp = row('cp-1');
    expect(within(cp).getByText('control-plane, master')).toBeInTheDocument();
    expect(within(cp).getByText('v1.23.17')).toBeInTheDocument();
    expect(within(cp).getByText('Ready')).toBeInTheDocument();
    expect(within(cp).getByText('Reporting')).toBeInTheDocument();
    expect(within(cp).getAllByText('100%', { selector: '.kp-num' })).toHaveLength(2); // cross-node, large payload
    expect(within(cp).getByText('98.5%')).toBeInTheDocument();
    expect(within(cp).getByText('Canary peers delivered')).toBeInTheDocument();
    expect(within(cp).getByText('Inactive')).toBeInTheDocument();
    expect(within(cp).getByRole('link', { name: '1' })).toHaveAttribute('href', '/nodes/cp-1#findings');

    const silent = row('worker-1');
    expect(within(silent).getByText('Silent')).toBeInTheDocument();
    expect(within(silent).getByText(/^Lease renewed 1 min ago$/)).toBeInTheDocument();
    // No report at all: probes and the upgrade window are unknown, not healthy.
    expect(within(silent).getAllByText('Not reported yet')).toHaveLength(2);

    const upgrading = row('worker-2');
    expect(within(upgrading).getByText('Not ready')).toBeInTheDocument();
    expect(within(upgrading).getByText('Cordoned')).toBeInTheDocument();
    expect(within(upgrading).getByText('cordoned, kubelet-version-changed')).toBeInTheDocument();
  });

  it('shows cross-node as not reported, and a canary warning, when the canary mesh is down', async () => {
    renderRoute('/nodes');
    await screen.findByRole('table', { name: 'Nodes' });

    const upgrading = row('worker-2');
    expect(within(upgrading).getByText('not reported')).toBeInTheDocument();
    const warning = within(upgrading).getByText('Canary mesh down: Unreachable').closest('.kp-status');
    expect(warning).toHaveClass('kp-status--investigate');
  });

  it('sorts by a column when its header is clicked', async () => {
    const { user } = renderRoute('/nodes');
    const table = await screen.findByRole('table', { name: 'Nodes' });
    const names = () => within(table).getAllByRole('link', { name: /^(cp-1|worker-1|worker-2)$/ }).map((a) => a.textContent);
    expect(names()).toEqual(['cp-1', 'worker-1', 'worker-2']);

    await user.click(within(table).getByRole('button', { name: /Agent/ }));
    expect(names()[0]).toBe('worker-1');
  });

  it('shows an empty state with no nodes', async () => {
    renderRoute('/nodes', { api: { 'GET /api/v1/nodes': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('No nodes yet')).toBeInTheDocument();
  });

  it('shows an error notice when the list fails', async () => {
    renderRoute('/nodes', { api: { 'GET /api/v1/nodes': problem(500, null, 'internal error') } });
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the node list');
  });
});

describe('NodeDetailView', () => {
  it('shows facts, probes, conditions and findings for a node', async () => {
    renderRoute('/nodes/cp-1');

    expect(await screen.findByText('6.8.0-45-generic')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'cp-1' })).toBeInTheDocument();
    const breadcrumb = screen.getByRole('navigation', { name: 'Breadcrumb' });
    expect(within(breadcrumb).getByRole('link', { name: 'Nodes' })).toHaveAttribute('href', '/nodes');
    expect(screen.getByText('containerd 1.7.18')).toBeInTheDocument();
    expect(screen.getByText('v2 (cgroup2fs)')).toBeInTheDocument();
    expect(screen.getByText('10-calico.conflist')).toBeInTheDocument();
    expect(screen.getByText('node-role.kubernetes.io/master:NoSchedule')).toBeInTheDocument();
    expect(screen.getByText('12 ms')).toBeInTheDocument();

    const conditions = screen.getByRole('table', { name: 'Report conditions' });
    for (const type of ['Reporting', 'FactsPublished', 'CanaryPeers']) {
      expect(within(conditions).getByText(type)).toBeInTheDocument();
    }
    expect(screen.getByText('No assessment has reported a finding about this node.')).toBeInTheDocument();
  });

  it('says what is not reported yet instead of inventing values', async () => {
    renderRoute('/nodes/worker-1');

    expect(await screen.findByText("The KubePulse agent on this node hasn't published NodeFacts.")).toBeInTheDocument();
    expect(screen.getByText('This node has no NodeReport yet.')).toBeInTheDocument();
    expect(screen.getByText("The agent hasn't marked an upgrade window for this node.")).toBeInTheDocument();
    expect(screen.getByText('No conditions reported yet')).toBeInTheDocument();
  });

  it('warns when the canary mesh is down and shows cross-node as not reported', async () => {
    renderRoute('/nodes/worker-2');

    const notice = await screen.findByRole('alert');
    expect(notice).toHaveTextContent('Canary mesh down for this node');
    expect(notice).toHaveTextContent('the local canary did not respond');
    expect(notice).toHaveTextContent('Check that the canary pod runs on this node.');
    expect(screen.getByText('Not reported: no pod-to-pod data from the canary')).toBeInTheDocument();
    const conditions = screen.getByRole('table', { name: 'Report conditions' });
    expect(within(conditions).getByText('False').closest('.kp-status')).toHaveClass('kp-status--investigate');
  });

  it('says when the node does not exist', async () => {
    renderRoute('/nodes/nope');
    expect(await screen.findByRole('alert')).toHaveTextContent('Node not found');
  });
});

describe('NodeDetailView: open incidents', () => {
  it("lists the node's own open incidents, asked of core by entity", async () => {
    const { api } = renderRoute('/nodes/worker-2');
    const section = await screen.findByRole('region', { name: 'Open incidents' });
    const link = await within(section).findByRole('link', { name: 'Node down' });
    expect(link).toHaveAttribute('href', `/incidents/${S15_INCIDENT_ID}`);
    expect(within(section).getByText('High')).toBeInTheDocument();
    const params = api.callsTo('GET', '/api/v1/incidents').at(-1)!.searchParams;
    expect(params.get('entity')).toBe('/Node//worker-2');
    expect(params.get('state')).toBe('open');
  });

  it('says when the node has no open incident', async () => {
    renderRoute('/nodes/cp-1');
    const section = await screen.findByRole('region', { name: 'Open incidents' });
    expect(await within(section).findByText('No open incidents')).toBeInTheDocument();
  });
});
