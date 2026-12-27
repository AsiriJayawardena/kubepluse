/**
 * Axes for the time-series charts, as pure functions: the span a chart covers, round ticks in UTC
 * (the zone of every other time in the dashboard; the chart library alone would use the browser's),
 * and round memory sizes. chartOptions.ts passes them to the library.
 */

const SECOND = 1_000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** Steps that give round clock times. Longer spans use whole days. */
const TIME_STEPS: readonly number[] = [
  ...[1, 2, 5, 10, 15, 30].map((n) => n * SECOND),
  ...[1, 2, 5, 10, 15, 30].map((n) => n * MINUTE),
  ...[1, 2, 3, 6, 12].map((n) => n * HOUR),
];

export type TimeSpan = readonly [Date, Date];

/**
 * What the time axis covers: the samples, edge to edge. `keep` are times that must show even without
 * a sample beside them (a rollout's steps), so they widen it. `near` are markers that widen it only
 * when they lie just outside, by at most a tenth. Null for fewer than two different times.
 */
export function timeSpan(samples: readonly Date[], { keep = [], near = [] }: { keep?: readonly Date[]; near?: readonly Date[] } = {}): TimeSpan | null {
  let first = Infinity;
  let last = -Infinity;
  for (const sample of samples) {
    first = Math.min(first, sample.getTime());
    last = Math.max(last, sample.getTime());
  }
  if (!(last > first)) return null;
  const slack = (last - first) / 10;
  const widen = [...keep.map((d) => d.getTime()), ...near.map((d) => d.getTime()).filter((t) => t >= first - slack && t <= last + slack)];
  return [new Date(Math.min(first, ...widen)), new Date(Math.max(last, ...widen))];
}

/** Round UTC times inside the span: as many as fit in `most`, at least one when the span has any. */
export function timeTicks([start, end]: TimeSpan, most = 6): Date[] {
  const from = start.getTime();
  const to = end.getTime();
  const inside = (step: number) => Math.floor(to / step) - Math.ceil(from / step) + 1;
  const step = TIME_STEPS.find((s) => inside(s) <= most) ?? Math.max(1, Math.ceil((to - from) / DAY / most)) * DAY;
  const ticks: Date[] = [];
  for (let at = Math.ceil(from / step) * step; at <= to; at += step) ticks.push(new Date(at));
  return ticks;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * One label per tick: `10:15`, with the day in front of the first tick and of each new day when the
 * ticks cross midnight, seconds when the ticks are that close, and the day alone for whole days.
 */
export function timeTickLabels(ticks: readonly Date[]): string[] {
  const day = (d: Date) => `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
  const clock = (d: Date) => d.toISOString().slice(11, ticks.some((t) => t.getUTCSeconds() !== 0) ? 19 : 16);
  if (ticks.length > 1 && ticks.every((t) => t.getTime() % DAY === 0)) return ticks.map(day);
  const crosses = new Set(ticks.map(day)).size > 1;
  return ticks.map((tick, i) => {
    const before = ticks[i - 1];
    return crosses && (!before || day(before) !== day(tick)) ? `${day(tick)} ${clock(tick)}` : clock(tick);
  });
}

/**
 * Round sizes from 0 to `highest`: steps are powers of two, so the labels read 256 MiB, 512 MiB
 * rather than the 954 MiB the library's decimal steps give.
 */
export function byteTicks(highest: number, most = 5): number[] {
  if (!(highest > 0)) return [0];
  let step = 1;
  while (highest / step > most) step *= 2;
  const ticks: number[] = [];
  for (let at = 0; at <= highest; at += step) ticks.push(at);
  return ticks;
}
