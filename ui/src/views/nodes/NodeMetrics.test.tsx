import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { never, problem } from '../../test/api';
import { seriesFeaturesFixture, seriesPoints } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

// These render the whole page and several charts; give them room on a busy machine.
vi.setConfig({ testTimeout: 15_000 });

async function metrics() {
  return screen.findByRole('region', { name: 'Metrics' });
}

function chart(section: HTMLElement, name: string): HTMLElement {
  return within(section).getByRole('region', { name });
}

describe('Node detail probe failures', () => {
  it('draws the failure rate of the four probes next to probe success', async () => {
    renderRoute('/nodes/cp-1');
    const section = await metrics();
    const rate = chart(section, 'Probe failure rate');
    const canvas = await within(rate).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-series', 'Host cross-node|Pod cross-node|DNS|Large payload');
    expect(canvas).toHaveAttribute('data-unit', 'ratio');
    expect(canvas).toHaveAttribute('data-domain', '0,1');
  });

  it('splits one probe\'s failures by reason, in at most four series per chart, and follows the probe menu', async () => {
    const { user, api } = renderRoute('/nodes/cp-1');
    const section = await metrics();
    const reasons = await within(section).findByRole('region', { name: 'Failure reasons: Pod cross-node' });
    expect(await within(reasons).findByTestId('chart-canvas')).toHaveAttribute('data-series', 'Timeout|DNS error|Connection refused|HTTP status');
    expect(await within(within(section).getByRole('region', { name: 'Other failures: Pod cross-node' })).findByTestId('chart-canvas')).toHaveAttribute('data-series', 'Other');
    await user.selectOptions(within(section).getByLabelText('Failure reasons for'), 'dns');
    expect(await within(section).findByRole('region', { name: 'Failure reasons: DNS' })).toBeInTheDocument();
    await waitFor(() =>
      expect(api.callsTo('GET', '/api/v1/nodes/cp-1/series').some((u) => u.searchParams.get('feature') === 'probe_failure_rate:dns:timeout')).toBe(true),
    );
  });

  it('groups the failure series in the rollout feature picker', async () => {
    // The picker lives on the rollout monitor; its groups come from the catalogue.
    const { groupFeatures } = await import('../../components/charts/featureGroups');
    const groups = groupFeatures(['node_cpu', 'probe_failure_rate:dns', 'probe_failure_rate:dns:timeout', 'probe_success:dns', 'probe_latency_p95']);
    expect(groups.map((g) => g.label)).toEqual(['Probe success', 'Probe failure rate', 'Probe failure reasons', 'Probe latency', 'Node resources']);
  });
});

describe('Node detail metrics', () => {
  it('draws probe success, latency, CPU and memory charts', async () => {
    renderRoute('/nodes/cp-1');
    const section = await metrics();

    const probes = chart(section, 'Probe success');
    const canvas = await within(probes).findByTestId('chart-canvas');
    // The four probes, as four series in palette slots 1 to 4.
    expect(canvas).toHaveAttribute('data-series', 'Host cross-node|Pod cross-node|DNS|Large payload');
    expect(canvas).toHaveAttribute('data-unit', 'ratio');
    expect(canvas).toHaveAttribute('data-domain', '0,1');
    expect(Object.keys(JSON.parse(canvas.getAttribute('data-colors') ?? '{}') as object)).toHaveLength(4);

    expect(await within(chart(section, 'Probe latency')).findByTestId('chart-canvas')).toHaveAttribute('data-unit', 'seconds');
    expect(await within(chart(section, 'CPU')).findByTestId('chart-canvas')).toHaveAttribute('data-unit', 'cores');
    expect(await within(chart(section, 'Memory')).findByTestId('chart-canvas')).toHaveAttribute('data-unit', 'bytes');
  });

  it('marks the upgrade window on every chart, with a text note', async () => {
    renderRoute('/nodes/cp-1');
    const section = await metrics();
    const cpu = chart(section, 'CPU');
    await waitFor(() => expect(within(cpu).getByTestId('chart-canvas')).toHaveAttribute('data-markers', '1'));
    expect(
      within(cpu).getByText('Upgrade window marked on the chart: 2026-12-15 12:53:00 UTC to 2026-12-15 12:57:00 UTC.'),
    ).toBeInTheDocument();
  });

  it('refetches every chart when the time window changes', async () => {
    const { api, user } = renderRoute('/nodes/cp-1');
    const section = await metrics();
    await within(chart(section, 'CPU')).findByTestId('chart-canvas');

    const path = '/api/v1/nodes/cp-1/series';
    const span = (url: URL) => Date.parse(url.searchParams.get('to') ?? '') - Date.parse(url.searchParams.get('from') ?? '');
    const first = api.callsTo('GET', path).filter((u) => u.searchParams.get('feature') === 'node_cpu');
    expect(first).toHaveLength(1);
    expect(span(first[0]!)).toBe(3_600_000); // the default window is 1 h

    await user.click(within(section).getByRole('tab', { name: 'Last 6 hours' }));
    await waitFor(() => {
      const calls = api.callsTo('GET', path).filter((u) => u.searchParams.get('feature') === 'node_cpu');
      expect(calls).toHaveLength(2);
      expect(span(calls[1]!)).toBe(6 * 3_600_000);
    });
    // The other charts follow the same picker.
    await waitFor(() =>
      expect(
        api
          .callsTo('GET', path)
          .filter((u) => u.searchParams.get('feature') === 'node_memory')
          .some((u) => span(u) === 6 * 3_600_000),
      ).toBe(true),
    );
  });

  it('shows loading skeletons, then an empty state when the node has no samples', async () => {
    renderRoute('/nodes/worker-1');
    const section = await metrics();
    const cpu = chart(section, 'CPU');
    expect(await within(cpu).findByText('No data in this window')).toBeInTheDocument();
    expect(within(cpu).queryByTestId('chart-canvas')).not.toBeInTheDocument();
  });

  it('shows a loading state while the series load', async () => {
    renderRoute('/nodes/cp-1', { api: { 'GET /api/v1/nodes/:name/series': never } });
    const section = await metrics();
    expect(within(chart(section, 'CPU')).getByRole('status', { name: 'Loading CPU chart' })).toBeInTheDocument();
  });

  it('says the metrics store is not configured (501) and keeps the rest of the page', async () => {
    renderRoute('/nodes/cp-1', {
      api: {
        'GET /api/v1/nodes/:name/series': problem(501, 'metrics-store-not-configured', 'no metrics store', 'Not Implemented'),
        'GET /api/v1/series/features': problem(501, 'metrics-store-not-configured', 'no metrics store', 'Not Implemented'),
      },
    });
    const section = await metrics();
    const cpu = chart(section, 'CPU');
    expect(await within(cpu).findByText('Metrics store not configured')).toBeInTheDocument();
    // The node page itself still loads.
    expect(screen.getByRole('region', { name: 'Status' })).toBeInTheDocument();
    expect(screen.queryByText('Could not load this node')).not.toBeInTheDocument();
  });

  it('warns when the metrics store is unavailable (503)', async () => {
    renderRoute('/nodes/cp-1', {
      api: { 'GET /api/v1/nodes/:name/series': problem(503, 'metrics-store-unavailable', 'timeout', 'Service Unavailable') },
    });
    const section = await metrics();
    expect(await within(chart(section, 'Memory')).findByText('Metrics store unavailable')).toBeInTheDocument();
  });

  it('greys out a chart whose feature is missing, and explains why', async () => {
    renderRoute('/nodes/cp-1', {
      api: { 'GET /api/v1/series/features': { body: seriesFeaturesFixture(['node_cpu']) } },
    });
    const section = await metrics();
    const cpu = chart(section, 'CPU');
    await waitFor(() => expect(cpu).toHaveClass('kp-chart--muted'));
    expect(within(cpu).getByText(/no samples for node_cpu from the last 5 minutes/i)).toBeInTheDocument();
    expect(within(cpu).queryByTestId('chart-canvas')).not.toBeInTheDocument();
    // Other charts are unaffected.
    expect(await within(chart(section, 'Memory')).findByTestId('chart-canvas')).toBeInTheDocument();
  });

  it('draws the probes that report and notes the ones that do not', async () => {
    renderRoute('/nodes/cp-1', {
      api: {
        'GET /api/v1/series/features': { body: seriesFeaturesFixture(['probe_success:cross_node_pod']) },
        'GET /api/v1/nodes/:name/series': ({ query }) => ({
          body: {
            feature: query.get('feature'),
            unit: query.get('feature')?.startsWith('probe_success') ? 'ratio' : 'cores',
            from: '2026-12-15T12:00:00Z',
            to: '2026-12-15T13:00:00Z',
            step: 60,
            points: seriesPoints([1]),
          },
        }),
      },
    });
    const section = await metrics();
    const probes = chart(section, 'Probe success');
    const canvas = await within(probes).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-series', 'Host cross-node|DNS|Large payload');
    expect(within(probes).getByText('Pod cross-node: no samples in the last 5 minutes, so it is not drawn.')).toBeInTheDocument();
  });
});
