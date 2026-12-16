import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import { ApiError } from '../../api/client';
import { TIME_WINDOWS } from '../../lib/timeWindow';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { SeriesPanel, type SeriesPanelProps } from './SeriesPanel';
import type { ChartSeries } from './seriesModel';

const WINDOW = TIME_WINDOWS[1]!;

function series(name: string, values: number[]): ChartSeries {
  return { name, points: values.map((value, i) => ({ date: new Date(Date.UTC(2026, 11, 15, 12, i)), value })) };
}

function apiError(status: number): ApiError {
  return new ApiError(status, null, `HTTP ${status}`);
}

function panel(props: Partial<SeriesPanelProps> = {}, theme: 'dark' | 'light' = 'dark') {
  const ui: ReactNode = (
    <ThemeProvider initialChoice={theme}>
      <SeriesPanel
        title="Probe success"
        status={{ state: 'ready' }}
        series={[series('DNS', [1, 0.5]), series('Large payload', [1, 1])]}
        unit="ratio"
        window={WINDOW}
        {...props}
      />
    </ThemeProvider>
  );
  return render(ui);
}

describe('SeriesPanel states', () => {
  it('shows a skeleton while loading, never a blank chart', () => {
    panel({ status: { state: 'loading' }, series: [] });
    expect(screen.getByRole('status', { name: 'Loading Probe success chart' })).toBeInTheDocument();
    expect(screen.queryByTestId('chart-canvas')).not.toBeInTheDocument();
  });

  it('explains an empty window with an empty state', async () => {
    panel({ series: [series('DNS', [])] });
    expect(await screen.findByText('No data in this window')).toBeInTheDocument();
    expect(screen.getByText(/no samples for probe success in the last hour/i)).toBeInTheDocument();
    expect(screen.queryByTestId('chart-canvas')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /view as table/i })).not.toBeInTheDocument();
  });

  it('shows "metrics store not configured" (501) as an informational notice', () => {
    panel({ status: { state: 'error', error: apiError(501) }, series: [] });
    const notice = screen.getByText('Metrics store not configured').closest('.kp-notice');
    expect(notice).toHaveClass('kp-notice--info');
    expect(screen.queryByTestId('chart-canvas')).not.toBeInTheDocument();
  });

  it('shows "metrics store unavailable" (503) as a warning and a store error (502) as an error', () => {
    const { unmount } = panel({ status: { state: 'error', error: apiError(503) }, series: [] });
    expect(screen.getByText('Metrics store unavailable').closest('.kp-notice')).toHaveClass('kp-notice--warning');
    unmount();
    panel({ status: { state: 'error', error: apiError(502) }, series: [] });
    expect(screen.getByText('Metrics store returned an error').closest('.kp-notice')).toHaveClass('kp-notice--error');
  });

  it('keeps the last data and warns when a refresh fails', async () => {
    panel({ status: { state: 'ready', stale: { error: apiError(503), updatedAt: Date.UTC(2026, 11, 15, 12, 30) } } });
    expect(screen.getByText('Showing stale data')).toBeInTheDocument();
    expect(screen.getByText(/Last updated 2026-12-15 12:30:00 UTC/)).toBeInTheDocument();
    expect(await screen.findByTestId('chart-canvas')).toBeInTheDocument();
  });

  it('greys out a feature with no samples and says why', () => {
    const { container } = panel({
      status: { state: 'unavailable', reason: 'No samples in the last 5 minutes.' },
      series: [],
    });
    expect(container.querySelector('.kp-chart--muted')).not.toBeNull();
    expect(screen.getByText('No samples in the last 5 minutes.')).toBeInTheDocument();
    expect(screen.queryByTestId('chart-canvas')).not.toBeInTheDocument();
  });
});

describe('SeriesPanel chart', () => {
  it('names the section and passes series, unit, theme and palette slots to the chart', async () => {
    panel({ domain: [0, 1] });
    const region = screen.getByRole('region', { name: 'Probe success' });
    const canvas = await within(region).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-series', 'DNS|Large payload');
    expect(canvas).toHaveAttribute('data-unit', 'ratio');
    expect(canvas).toHaveAttribute('data-theme', 'g100');
    expect(canvas).toHaveAttribute('data-domain', '0,1');
    // Slots 1 and 2, in order (Blue 40 and Cyan 40 in dark, from @carbon/colors).
    const colors = JSON.parse(canvas.getAttribute('data-colors') ?? '{}') as Record<string, string>;
    expect(Object.keys(colors)).toEqual(['DNS', 'Large payload']);
    expect(new Set(Object.values(colors)).size).toBe(2);
  });

  it('uses the Carbon g10 theme and the light palette in the light theme', async () => {
    const dark = panel();
    const darkColors = (await dark.findByTestId('chart-canvas')).getAttribute('data-colors');
    dark.unmount();
    panel({}, 'light');
    const canvas = await screen.findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-theme', 'g10');
    expect(canvas.getAttribute('data-colors')).not.toBe(darkColors);
  });

  it('draws more than four series as small multiples, one chart each, worst first', async () => {
    const nodes = ['n1', 'n2', 'n3', 'n4', 'n5'].map((n, i) => series(n, [1 - i * 0.1]));
    panel({ series: nodes, order: 'lowest-first' });
    const canvases = await screen.findAllByTestId('chart-canvas');
    expect(canvases).toHaveLength(5);
    expect(canvases.map((c) => c.getAttribute('data-series'))).toEqual(['n5', 'n4', 'n3', 'n2', 'n1']);
    expect(canvases.every((c) => c.getAttribute('data-compact') === 'true')).toBe(true);
    // Each multiple uses palette slot 1.
    expect(new Set(canvases.map((c) => Object.values(JSON.parse(c.getAttribute('data-colors') ?? '{}') as object)[0])).size).toBe(1);
  });

  it('notes the upgrade window in text as well as on the chart', async () => {
    panel({
      markers: [{ start: new Date('2026-12-15T12:01:00Z'), end: new Date('2026-12-15T12:03:00Z'), ongoing: false }],
    });
    expect(await screen.findByText(/Upgrade window marked on the chart: 2026-12-15 12:01:00 UTC to 2026-12-15 12:03:00 UTC/)).toBeInTheDocument();
    expect(screen.getByTestId('chart-canvas')).toHaveAttribute('data-markers', '1');
  });
});

describe('View as table', () => {
  it('toggles between the chart and a data table with formatted values', async () => {
    const user = userEvent.setup();
    panel({ series: [series('DNS', [1, 0.985])] });
    await screen.findByTestId('chart-canvas');

    const toggle = screen.getByRole('button', { name: 'View as table' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await user.click(toggle);

    const table = screen.getByRole('table', { name: 'Probe success, data table' });
    expect(within(table).getByRole('columnheader', { name: /DNS/ })).toBeInTheDocument();
    expect(within(table).getByText('98.5%')).toBeInTheDocument();
    expect(within(table).getByText('2026-12-15 12:01:00 UTC')).toBeInTheDocument();
    expect(screen.queryByTestId('chart-canvas')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'View as chart' }));
    expect(await screen.findByTestId('chart-canvas')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('pages long tables', async () => {
    const user = userEvent.setup();
    panel({ series: [series('DNS', Array.from({ length: 120 }, (_, i) => i / 120))] });
    await screen.findByTestId('chart-canvas');
    await user.click(screen.getByRole('button', { name: 'View as table' }));
    expect(screen.getByText('Showing the latest 50 of 120 samples.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show more' }));
    expect(screen.getByText('Showing the latest 100 of 120 samples.')).toBeInTheDocument();
  });
});
