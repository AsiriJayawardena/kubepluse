import { describe, expect, it } from 'vitest';

import { activeIntervals, layoutSeries, MAX_MULTIPLES, pivotRows, toChartPoints, type ChartSeries } from './seriesModel';

function series(name: string, values: number[]): ChartSeries {
  return {
    name,
    points: values.map((value, i) => ({ date: new Date(Date.UTC(2026, 11, 15, 12, i)), value })),
  };
}

describe('toChartPoints', () => {
  it('parses RFC 3339 timestamps and drops bad samples', () => {
    const points = toChartPoints([
      ['2026-12-15T12:00:00Z', 1],
      ['not a time', 2],
      ['2026-12-15T12:01:00Z', Number.NaN],
    ]);
    expect(points).toEqual([{ date: new Date('2026-12-15T12:00:00Z'), value: 1 }]);
  });
});

describe('layoutSeries', () => {
  it('keeps up to four series in one chart and drops empty ones', () => {
    const layout = layoutSeries([series('a', [1]), series('b', []), series('c', [1])], 'lowest-first');
    expect(layout.mode).toBe('single');
    expect(layout.series.map((s) => s.name)).toEqual(['a', 'c']);
  });

  it('splits more than four into small multiples, lowest first', () => {
    const all = ['n1', 'n2', 'n3', 'n4', 'n5'].map((n, i) => series(n, [1 - i * 0.1]));
    const layout = layoutSeries(all, 'lowest-first');
    expect(layout.mode).toBe('multiples');
    expect(layout.series.map((s) => s.name)).toEqual(['n5', 'n4', 'n3', 'n2', 'n1']);
  });

  it('puts the highest first for usage and caps the number drawn', () => {
    const all = Array.from({ length: 15 }, (_, i) => series(`n${String(i).padStart(2, '0')}`, [i]));
    const layout = layoutSeries(all, 'highest-first');
    expect(layout.series).toHaveLength(MAX_MULTIPLES);
    expect(layout.series[0]?.name).toBe('n14');
    expect(layout.omitted).toBe(3);
  });
});

describe('pivotRows', () => {
  it('makes one row per timestamp, newest first', () => {
    const rows = pivotRows([series('a', [1, 2]), { name: 'b', points: [{ date: new Date(Date.UTC(2026, 11, 15, 12, 1)), value: 9 }] }]);
    expect(rows.map((r) => r.time)).toEqual(['2026-12-15T12:01:00.000Z', '2026-12-15T12:00:00.000Z']);
    expect(rows[0]?.values).toEqual({ a: 2, b: 9 });
    expect(rows[1]?.values).toEqual({ a: 1 });
  });
});

describe('activeIntervals', () => {
  it('finds runs of an active upgrade window', () => {
    const s = series('upgrade_window', [0, 1, 1, 0, 0, 1, 1]);
    const intervals = activeIntervals(s.points);
    expect(intervals).toHaveLength(2);
    expect(intervals[0]).toMatchObject({ ongoing: false });
    expect(intervals[0]?.start).toEqual(new Date(Date.UTC(2026, 11, 15, 12, 1)));
    expect(intervals[0]?.end).toEqual(new Date(Date.UTC(2026, 11, 15, 12, 3)));
    expect(intervals[1]).toMatchObject({ ongoing: true });
  });

  it('returns nothing when the window never opened', () => {
    expect(activeIntervals(series('w', [0, 0, 0]).points)).toEqual([]);
  });
});
