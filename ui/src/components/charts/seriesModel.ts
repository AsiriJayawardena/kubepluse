/**
 * Pure helpers between the series API and the chart: shaping points, the table pivot, small
 * multiples ordering and the upgrade-window intervals drawn as markers.
 */
import { MAX_SERIES } from '../../theme/palette';

export interface ChartPoint {
  date: Date;
  value: number;
}

export interface ChartSeries {
  name: string;
  points: ChartPoint[];
}

/** Core's `[[ts, value]]` pairs as chart points. Unparsable timestamps are dropped. */
export function toChartPoints(points: ReadonlyArray<readonly [string, number]>): ChartPoint[] {
  const out: ChartPoint[] = [];
  for (const [ts, value] of points) {
    const date = new Date(ts);
    if (!Number.isNaN(date.getTime()) && Number.isFinite(value)) out.push({ date, value });
  }
  return out;
}

export function hasData(series: readonly ChartSeries[]): boolean {
  return series.some((s) => s.points.length > 0);
}

export function latest(series: ChartSeries): ChartPoint | null {
  return series.points.at(-1) ?? null;
}

function mean(series: ChartSeries): number {
  if (series.points.length === 0) return Number.NaN;
  return series.points.reduce((sum, p) => sum + p.value, 0) / series.points.length;
}

/** Most small multiples drawn at once; a larger cluster shows the most notable nodes. */
export const MAX_MULTIPLES = 12;

export type MultipleOrder = 'lowest-first' | 'highest-first';

export interface Layout {
  mode: 'single' | 'multiples';
  /** Series to draw (empty ones removed). */
  series: ChartSeries[];
  /** Series left out because there were more than MAX_MULTIPLES. */
  omitted: number;
}

/**
 * One chart holds at most four series (docs/specs/ui-design.md, "Data palette"). More than that
 * become small multiples, one chart per series, with the most notable first (lowest success,
 * highest usage) and at most MAX_MULTIPLES shown. Series with no points are dropped.
 */
export function layoutSeries(all: readonly ChartSeries[], order: MultipleOrder): Layout {
  const series = all.filter((s) => s.points.length > 0);
  if (series.length <= MAX_SERIES) return { mode: 'single', series, omitted: 0 };
  const sign = order === 'lowest-first' ? 1 : -1;
  const sorted = [...series].sort((a, b) => sign * (mean(a) - mean(b)) || a.name.localeCompare(b.name));
  return {
    mode: 'multiples',
    series: sorted.slice(0, MAX_MULTIPLES),
    omitted: Math.max(0, sorted.length - MAX_MULTIPLES),
  };
}

export interface TableRow {
  /** ISO timestamp. */
  time: string;
  values: Record<string, number | undefined>;
}

/** Pivots series into one row per timestamp (newest first), for the "View as table" view. */
export function pivotRows(series: readonly ChartSeries[]): TableRow[] {
  const rows = new Map<number, TableRow>();
  for (const s of series) {
    for (const p of s.points) {
      const key = p.date.getTime();
      let row = rows.get(key);
      if (!row) {
        row = { time: p.date.toISOString(), values: {} };
        rows.set(key, row);
      }
      row.values[s.name] = p.value;
    }
  }
  return [...rows.entries()].sort((a, b) => b[0] - a[0]).map(([, row]) => row);
}

export interface Interval {
  start: Date;
  /** The window ended (or the data did) while it was still active: `end` is the last sample. */
  end: Date;
  ongoing: boolean;
}

/** Runs of `upgrade_window` samples at or above 0.5. */
export function activeIntervals(points: readonly ChartPoint[]): Interval[] {
  const out: Interval[] = [];
  let start: Date | null = null;
  let last: Date | null = null;
  for (const p of points) {
    if (p.value >= 0.5) {
      start ??= p.date;
      last = p.date;
    } else if (start && last) {
      out.push({ start, end: p.date, ongoing: false });
      start = null;
      last = null;
    }
  }
  if (start && last) out.push({ start, end: last, ongoing: true });
  return out;
}

/** Merges per-series intervals (one per series) into one list by start time. */
export function sortIntervals(intervals: readonly Interval[]): Interval[] {
  return [...intervals].sort((a, b) => a.start.getTime() - b.start.getTime());
}
