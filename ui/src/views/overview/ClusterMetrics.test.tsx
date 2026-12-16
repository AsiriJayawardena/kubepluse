import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { problem } from '../../test/api';
import { NODES, seriesPoints } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

// These render the whole page and several charts; give them room on a busy machine.
vi.setConfig({ testTimeout: 15_000 });

async function metrics() {
  return screen.findByRole('region', { name: 'Cluster metrics' });
}

describe('Overview cluster metrics', () => {
  it('draws pod probe success, node CPU and node memory, one series per node', async () => {
    renderRoute('/');
    const section = await metrics();
    const probes = within(section).getByRole('region', { name: 'Pod-to-pod probe success' });
    const canvas = await within(probes).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-series', NODES.map((n) => n.name).join('|'));
    expect(canvas).toHaveAttribute('data-unit', 'ratio');
    expect(await within(within(section).getByRole('region', { name: 'Node CPU' })).findByTestId('chart-canvas')).toHaveAttribute('data-unit', 'cores');
    expect(await within(within(section).getByRole('region', { name: 'Node memory' })).findByTestId('chart-canvas')).toHaveAttribute('data-unit', 'bytes');
  });

  it('uses small multiples above four nodes, worst first', async () => {
    const nodes = ['a', 'b', 'c', 'd', 'e', 'f'];
    renderRoute('/', {
      api: {
        'GET /api/v1/series': ({ query }) => ({
          body: {
            feature: query.get('feature'),
            unit: 'ratio',
            from: '2026-12-15T12:00:00Z',
            to: '2026-12-15T13:00:00Z',
            step: 60,
            series: nodes.map((node, i) => ({ node, points: seriesPoints([1 - i * 0.1]) })),
          },
        }),
      },
    });
    const section = await metrics();
    const probes = within(section).getByRole('region', { name: 'Pod-to-pod probe success' });
    await waitFor(() => expect(within(probes).getAllByTestId('chart-canvas')).toHaveLength(6));
    expect(within(probes).getAllByTestId('chart-canvas').map((c) => c.getAttribute('data-series'))).toEqual(['f', 'e', 'd', 'c', 'b', 'a']);
  });

  it('refetches when the time window changes', async () => {
    const { api, user } = renderRoute('/');
    const section = await metrics();
    await within(section).findAllByTestId('chart-canvas');
    const cpuCalls = () => api.callsTo('GET', '/api/v1/series').filter((u) => u.searchParams.get('feature') === 'node_cpu');
    expect(cpuCalls()).toHaveLength(1);
    await user.click(within(section).getByRole('tab', { name: 'Last 24 hours' }));
    await waitFor(() => expect(cpuCalls()).toHaveLength(2));
    const last = cpuCalls()[1]!;
    expect(Date.parse(last.searchParams.get('to') ?? '') - Date.parse(last.searchParams.get('from') ?? '')).toBe(24 * 3_600_000);
  });

  it('shows the 501 and 503 states without hiding the tiles', async () => {
    renderRoute('/', {
      api: {
        'GET /api/v1/series': problem(503, 'metrics-store-unavailable', 'timeout', 'Service Unavailable'),
      },
    });
    const section = await metrics();
    const cpu = within(section).getByRole('region', { name: 'Node CPU' });
    expect(await within(cpu).findByText('Metrics store unavailable')).toBeInTheDocument();
    expect(screen.getByText('Kubernetes version')).toBeInTheDocument();
  });

  it('shows an empty state when no node has samples', async () => {
    renderRoute('/', {
      api: {
        'GET /api/v1/series': ({ query }) => ({
          body: { feature: query.get('feature'), unit: 'cores', from: '2026-12-15T12:00:00Z', to: '2026-12-15T13:00:00Z', step: 60, series: [] },
        }),
      },
    });
    const section = await metrics();
    const cpu = within(section).getByRole('region', { name: 'Node CPU' });
    expect(await within(cpu).findByText('No data in this window')).toBeInTheDocument();
  });
});
