import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { chartRenders } from '../../test/setup';
import { renderRoute } from '../../test/render';
import { stepFor, TIME_WINDOWS } from '../../lib/timeWindow';
import { canvasPropsEqual } from './canvasEquality';
import { toChartPoints } from './seriesModel';

vi.setConfig({ testTimeout: 15_000 });

afterEach(() => vi.useRealTimers());

describe('charts do not redraw for unrelated renders', () => {
  async function settled(path: string, region: string) {
    const view = renderRoute(path);
    const section = await screen.findByRole('region', { name: region });
    await waitFor(() => expect(within(section).getAllByTestId('chart-canvas').length).toBeGreaterThan(0));
    // Let every chart finish its first draw.
    await waitFor(() => {
      const before = chartRenders.count;
      return new Promise<void>((r) => setTimeout(r, 150)).then(() => expect(chartRenders.count).toBe(before));
    });
    return { ...view, section };
  }

  it('node page: the 5 s clock and unrelated SSE events leave the canvases alone', async () => {
    const { stream } = await settled('/nodes/cp-1', 'Metrics');
    const base = chartRenders.count;
    expect(base).toBeGreaterThan(0);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(11_000); // two ticks of useNow(5_000), plus a status poll
    });
    stream.emit('finding.created', { id: 'f_x' });
    stream.emit('agent.recovered', { node: 'worker-1' });
    stream.emit('remediation.updated', { id: 's_1', finding_id: 'f_x', state: 'running', valid: null });
    stream.emit('change.recorded', { id: 'c_1', object: 'apps/Deployment/shop/web' });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500); // past the SSE coalescing window, so the refetches happen
    });
    expect(chartRenders.count).toBe(base);
  });

  it('overview: the 10 s clock and unrelated SSE events leave the canvases alone', async () => {
    const { stream } = await settled('/', 'Cluster metrics');
    const base = chartRenders.count;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(21_000);
    });
    stream.emit('finding.resolved', { id: 'f_x' });
    stream.emit('assessment.updated', { id: 'to-1-24' });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(chartRenders.count).toBe(base);
  });

  it('a reconnect does not refetch the series', async () => {
    const { stream, api } = await settled('/', 'Cluster metrics');
    const calls = () => api.callsTo('GET', '/api/v1/series').length;
    const before = calls();
    stream.reconnected();
    await new Promise((r) => setTimeout(r, 200));
    expect(calls()).toBe(before);
  });
});

describe('redraw policy', () => {
  const base = {
    series: [],
    unit: 'ratio',
    theme: 'g100' as const,
    colors: { a: 'x' },
    markerColor: 'c',
    height: '1px',
    domain: [0, 1] as const,
    markers: [],
  };

  it('ignores fresh literals with the same values, but not new data', () => {
    expect(canvasPropsEqual(base, { ...base, colors: { a: 'x' }, domain: [0, 1] })).toBe(true);
    expect(canvasPropsEqual(base, { ...base, series: [] })).toBe(false);
    expect(canvasPropsEqual(base, { ...base, colors: { a: 'y' } })).toBe(false);
    expect(canvasPropsEqual(base, { ...base, theme: 'g10' })).toBe(false);
  });
});

describe('request step', () => {
  it('caps a series at about 240 points', () => {
    for (const w of TIME_WINDOWS) expect(w.seconds / stepFor(w)).toBeLessThanOrEqual(240);
    expect(TIME_WINDOWS.map(stepFor)).toEqual([15, 15, 90, 360, 2520]);
  });

  it('is sent on node and cluster series requests', async () => {
    const { api } = renderRoute('/nodes/cp-1');
    await screen.findByRole('region', { name: 'Metrics' });
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/nodes/cp-1/series').length).toBeGreaterThan(0));
    for (const url of api.callsTo('GET', '/api/v1/nodes/cp-1/series')) expect(url.searchParams.get('step')).toBe('15');
  });

  it('is sent on the overview series and follows the window', async () => {
    const { api, user } = renderRoute('/');
    const section = await screen.findByRole('region', { name: 'Cluster metrics' });
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/series').length).toBeGreaterThan(0));
    await user.click(within(section).getByRole('tab', { name: 'Last 24 hours' }));
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/series').some((u) => u.searchParams.get('step') === '360')).toBe(true));
  });
});

describe('series reference stability', () => {
  it('identical refetched data keeps the same data reference (structural sharing)', async () => {
    const { queryClient } = renderRoute('/');
    const section = await screen.findByRole('region', { name: 'Cluster metrics' });
    await within(section).findAllByTestId('chart-canvas');
    const cached = () => queryClient.getQueriesData({ queryKey: ['series', 'cluster'] }).map(([, d]) => d);
    const first = cached();
    expect(first.length).toBeGreaterThan(0);
    await queryClient.refetchQueries({ queryKey: ['series', 'cluster'] });
    const second = cached();
    expect(second.map((d, i) => d === first[i])).toEqual(second.map(() => true));
  });

  it('toChartPoints is the only transform, so memoized series follow data identity', () => {
    const pts = [['2026-12-15T12:00:00Z', 1]] as const;
    expect(toChartPoints(pts)).not.toBe(toChartPoints(pts)); // new array each call: callers must memoize on data
  });
});
