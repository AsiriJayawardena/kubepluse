import { describe, expect, it } from 'vitest';

import { buildChartData, buildChartOptions, type CanvasOptionsInput } from './chartOptions';
import type { ChartSeries } from './seriesModel';

const series: ChartSeries[] = [
  {
    name: 'DNS',
    points: [
      { date: new Date('2026-12-15T12:00:00Z'), value: 1 },
      { date: new Date('2026-12-15T12:01:00Z'), value: 0.5 },
      { date: new Date('2026-12-15T12:02:00Z'), value: 0.25 },
      { date: new Date('2026-12-15T12:03:00Z'), value: 0 },
    ],
  },
];

function input(overrides: Partial<CanvasOptionsInput> = {}): CanvasOptionsInput {
  return {
    series,
    unit: 'ratio',
    theme: 'g100',
    colors: { DNS: 'palette-slot-1' },
    markerColor: 'context',
    height: '260px',
    ...overrides,
  };
}

describe('buildChartData', () => {
  it('flattens series into group, date and value rows', () => {
    const rows = buildChartData(series);
    expect(rows).toHaveLength(4);
    expect(rows[0]).toEqual({ group: 'DNS', date: new Date('2026-12-15T12:00:00Z'), value: 1 });
  });
});

describe('buildChartOptions', () => {
  it('uses the Carbon theme and the palette colour scale it is given', () => {
    const options = buildChartOptions(input({ theme: 'g10' }));
    expect(options.theme).toBe('g10');
    expect(options.color?.scale).toEqual({ DNS: 'palette-slot-1' });
  });

  it('formats ticks and tooltips by unit', () => {
    const ratio = buildChartOptions(input({ domain: [0, 1] }));
    expect(ratio.axes?.left?.domain).toEqual([0, 1]);
    expect(ratio.axes?.left?.ticks?.formatter?.(0.5, 0)).toBe('50%');
    expect(ratio.tooltip?.valueFormatter?.(0.985, 'DNS')).toBe('98.5%');
    const bytes = buildChartOptions(input({ unit: 'bytes' }));
    expect(bytes.axes?.left?.ticks?.formatter?.(1.5 * 1024 ** 3, 0)).toBe('1.5 GiB');
    expect(bytes.axes?.left?.title).toBe('Memory');
  });

  it('turns on CSV and PNG export, and the legend, except in small multiples', () => {
    const full = buildChartOptions(input());
    expect(full.toolbar?.enabled).toBe(true);
    expect(full.toolbar?.controls?.map((c) => c.type)).toEqual(['Export as CSV', 'Export as PNG']);
    expect(full.legend?.enabled).toBe(true);
    const compact = buildChartOptions(input({ compact: true }));
    expect(compact.toolbar?.enabled).toBe(false);
    expect(compact.legend?.enabled).toBe(false);
  });

  it('draws upgrade windows as labelled vertical thresholds in the context colour', () => {
    const options = buildChartOptions(
      input({
        markers: [
          { start: new Date('2026-12-15T12:01:00Z'), end: new Date('2026-12-15T12:02:00Z'), ongoing: false },
          { start: new Date('2026-12-15T12:03:00Z'), end: new Date('2026-12-15T12:03:00Z'), ongoing: true },
        ],
      }),
    );
    const thresholds = options.axes?.bottom?.thresholds ?? [];
    expect(thresholds.map((t) => t.label)).toEqual([
      'Upgrade window starts',
      'Upgrade window ends',
      'Upgrade window starts',
    ]);
    expect(thresholds.every((t) => t.fillColor === 'context')).toBe(true);
  });

  it('has animations off', () => {
    expect(buildChartOptions(input()).animations).toBe(false);
  });

  it('draws lines only, except for a lone sample that cannot make a line', () => {
    expect(buildChartOptions(input({ series: [{ name: 'DNS', points: series[0]!.points.slice(0, 1) }] })).points?.enabled).toBe(true);
    expect(buildChartOptions(input({ series: [{ name: 'DNS', points: series[0]!.points.slice(0, 2) }] })).points?.enabled).toBe(false);
    expect(buildChartOptions(input()).points?.enabled).toBe(false);
  });
});
