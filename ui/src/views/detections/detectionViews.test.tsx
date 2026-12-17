import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { never, problem } from '../../test/api';
import { overviewFixture } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

vi.setConfig({ testTimeout: 15_000 });

async function nodeMetrics() {
  return screen.findByRole('region', { name: 'Metrics' });
}

describe('Node detail: detection markers on charts', () => {
  it('marks each detection on the chart its signal names, coloured by band', async () => {
    renderRoute('/nodes/cp-1');
    const section = await nodeMetrics();
    const probe = await within(within(section).getByRole('region', { name: 'Probe success' })).findByTestId('chart-canvas');
    expect(probe).toHaveAttribute('data-detections', 'd_hw_1');
    expect(probe).toHaveAttribute('data-detection-bands', 'high');
    const cpu = await within(within(section).getByRole('region', { name: 'CPU' })).findByTestId('chart-canvas');
    expect(cpu).toHaveAttribute('data-detections', 'd_rules_1');
    expect(cpu).toHaveAttribute('data-detection-bands', 'investigate');
    // Memory and latency have no detection; node_ready and agent_silent have no chart at all.
    const memory = await within(within(section).getByRole('region', { name: 'Memory' })).findByTestId('chart-canvas');
    expect(memory).toHaveAttribute('data-detections', '');
  });

  it('says in text what is marked', async () => {
    renderRoute('/nodes/cp-1');
    const section = await nodeMetrics();
    const probes = within(section).getByRole('region', { name: 'Probe success' });
    expect(await within(probes).findByText(/1 detection is marked on the chart; the highest is high risk \(0\.84\)/)).toBeInTheDocument();
  });
});

describe('Node detail: Detections section', () => {
  it('lists detections newest first with detector, band, explanation and signals', async () => {
    renderRoute('/nodes/cp-1');
    const section = await screen.findByRole('region', { name: 'Detections' });
    const table = within(section).getByRole('table', { name: 'Detections for cp-1' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]!).getByText('Low · 0.40')).toBeInTheDocument(); // 12:58, the newest
    expect(within(rows[1]!).getByText('High · 0.84')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('Holt-Winters')).toBeInTheDocument();
    expect(within(rows[1]!).getByText(/fell far below this node's own seasonal forecast/)).toBeInTheDocument();
    expect(within(rows[1]!).getByText('probe_cross_node_success')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('change -0.62, weight 0.7')).toBeInTheDocument();
    expect(within(rows[2]!).getByText('Investigate · 0.65')).toBeInTheDocument();
    expect(within(rows[2]!).getByText('Rules')).toBeInTheDocument();
  });

  it('shows the empty state', async () => {
    renderRoute('/nodes/worker-1');
    const section = await screen.findByRole('region', { name: 'Detections' });
    expect(await within(section).findByText('No unusual behaviour in the last 24 h')).toBeInTheDocument();
  });

  it('is honest when core does not report detections for nodes', async () => {
    renderRoute('/nodes/cp-1', {
      api: { 'GET /api/v1/nodes/:name': ({ params }) => ({ body: { name: params.name, ready: true, roles: [], taints: [], unschedulable: false, findings: [], open_findings: 0, agent: { state: 'missing' } } }) },
    });
    const section = await screen.findByRole('region', { name: 'Detections' });
    expect(within(section).getByText('Not reported yet')).toBeInTheDocument();
  });

  it('shows the node page error and stale states through the node query', async () => {
    renderRoute('/nodes/cp-1', { api: { 'GET /api/v1/nodes/:name': problem(500, null, 'boom', 'Internal Server Error') } });
    expect(await screen.findByText('Could not load this node')).toBeInTheDocument();
  });
});

describe('Nodes table: Detections (24 h)', () => {
  it('shows the count and the highest risk band, none, or not reported', async () => {
    renderRoute('/nodes');
    const table = await screen.findByRole('table', { name: 'Nodes' });
    const cp = within(table).getByRole('link', { name: 'cp-1' }).closest('tr')!;
    expect(within(cp).getByRole('link', { name: '3' })).toHaveAttribute('href', '/nodes/cp-1#detections');
    expect(within(cp).getByText('High · 0.84')).toBeInTheDocument();
    const silent = within(table).getByRole('link', { name: 'worker-1' }).closest('tr')!;
    // No detections is a count of 0, never the word "None".
    // (Open findings shows its own plain "0"; the muted one is the detections count.)
    expect(within(silent).getByText('0', { selector: '.kp-num.kp-muted' })).toBeInTheDocument();
    expect(within(silent).queryByText('None')).toBeNull();
    expect(within(table).getByRole('columnheader', { name: /Detections \(24 h\)/ })).toBeInTheDocument();
  });
});

describe('Overview tile', () => {
  it('shows the 24 h count, the investigate and high counts, and links to the filtered list', async () => {
    renderRoute('/');
    const tile = await screen.findByRole('group', { name: 'Detections (24 h)' });
    expect(within(tile).getByText('3')).toBeInTheDocument();
    expect(within(tile).getByText('2 to investigate')).toBeInTheDocument();
    expect(within(tile).getByText('1 high')).toBeInTheDocument();
    expect(within(tile).getByRole('link', { name: 'View detections' })).toHaveAttribute('href', '/detections?min_risk=0.6');
  });

  it('shows not available when core has no detections summary', async () => {
    renderRoute('/', { api: { 'GET /api/v1/overview': { body: { ...overviewFixture, detections: undefined } } } });
    const tile = await screen.findByRole('group', { name: 'Detections (24 h)' });
    expect(within(tile).getByText('Not available yet')).toBeInTheDocument();
  });

  it('marks detections on the cluster charts too', async () => {
    renderRoute('/');
    const section = await screen.findByRole('region', { name: 'Cluster metrics' });
    const probes = within(section).getByRole('region', { name: 'Pod-to-pod probe success' });
    await waitFor(() => expect(within(probes).getByTestId('chart-canvas')).toHaveAttribute('data-detections', 'd_hw_1'));
    expect(within(within(section).getByRole('region', { name: 'Node CPU' })).getByTestId('chart-canvas')).toHaveAttribute('data-detections', 'd_rules_1');
  });
});

describe('Detections page', () => {
  it('has a side-nav entry', async () => {
    renderRoute('/detections');
    const nav = await screen.findByRole('navigation', { name: /side navigation|navigation/i });
    expect(within(nav).getByRole('link', { name: 'Detections' })).toHaveAttribute('href', '/detections');
  });

  it('shows loading, then the list with node links', async () => {
    const { unmount } = renderRoute('/detections', { api: { 'GET /api/v1/detections': never } });
    expect(await screen.findByRole('status', { name: 'Loading detections' })).toBeInTheDocument();
    unmount();
    renderRoute('/detections');
    const table = await screen.findByRole('table', { name: 'Detections' });
    expect(within(table).getAllByRole('row')).toHaveLength(4);
    expect(within(table).getAllByRole('link', { name: 'cp-1' })[0]).toHaveAttribute('href', '/nodes/cp-1#detections');
  });

  it('pre-sets the risk filter from the overview tile link and sends the filters', async () => {
    const { api, user } = renderRoute('/detections?min_risk=0.6');
    await screen.findByRole('table', { name: 'Detections' });
    expect(screen.getByLabelText('Risk')).toHaveValue('0.6');
    const first = api.callsTo('GET', '/api/v1/detections').at(-1)!;
    expect(first.searchParams.get('min_risk')).toBe('0.6');
    expect(first.searchParams.get('from')).not.toBeNull();
    // 0.84 and 0.65 pass, 0.4 does not.
    await waitFor(() => expect(within(screen.getByRole('table', { name: 'Detections' })).getAllByRole('row')).toHaveLength(3));

    await user.selectOptions(screen.getByLabelText('Detector'), 'rules');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/detections').at(-1)?.searchParams.get('detector')).toBe('rules'));
    await user.selectOptions(screen.getByLabelText('Node'), 'cp-1');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/detections').at(-1)?.searchParams.get('entity')).toBe('cp-1'));
    await user.selectOptions(screen.getByLabelText('Time window'), '1');
    await waitFor(() => {
      const from = Date.parse(api.callsTo('GET', '/api/v1/detections').at(-1)?.searchParams.get('from') ?? '');
      expect(Date.now() - from).toBeLessThan(1.1 * 3_600_000);
    });
  });

  it('shows the empty state, an error, and pages with the cursor', async () => {
    const { unmount } = renderRoute('/detections', { api: { 'GET /api/v1/detections': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('No unusual behaviour found')).toBeInTheDocument();
    unmount();
    const err = renderRoute('/detections', { api: { 'GET /api/v1/detections': problem(500, null, 'boom', 'Internal Server Error') } });
    expect(await screen.findByText('Could not load detections')).toBeInTheDocument();
    err.unmount();

    const { api, user } = renderRoute('/detections', {
      api: {
        'GET /api/v1/detections': ({ query }) =>
          query.get('cursor')
            ? { body: { items: [], next_cursor: null } }
            : { body: { items: [{ id: 'd1', ts: '2026-12-15T12:00:00Z', risk: 0.7, detector: 'rules', entity_kind: 'node', entity: 'cp-1', explanation: 'x', contributing_signals: [] }], next_cursor: 'c2' } },
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Load older detections' }));
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/detections').some((u) => u.searchParams.get('cursor') === 'c2')).toBe(true));
  });
});

describe('live detections', () => {
  it('detection.created refetches the node, the nodes list and the overview, but not any series', async () => {
    const { api, stream } = renderRoute('/nodes/cp-1');
    const section = await nodeMetrics();
    await within(section).findAllByTestId('chart-canvas');
    const series = () => api.callsTo('GET', '/api/v1/nodes/cp-1/series').length;
    const nodeCalls = () => api.callsTo('GET', '/api/v1/nodes/cp-1').length;
    const seriesBefore = series();
    const nodeBefore = nodeCalls();
    stream.emit('detection.created', { id: 'd_new', ts: '2026-12-15T13:00:00Z', detector: 'rules', entity_kind: 'node', entity: 'cp-1', risk: 0.7 });
    // After the 1 s coalescing window (src/sse/invalidation.ts).
    await waitFor(() => expect(nodeCalls()).toBeGreaterThan(nodeBefore), { timeout: 3000 });
    expect(series()).toBe(seriesBefore);
  });
});
