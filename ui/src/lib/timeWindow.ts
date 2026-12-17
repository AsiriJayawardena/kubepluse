/**
 * Chart time windows (docs/specs/api.md, "Series catalogue": a window is at most 7 d). The picker
 * offers these five. Each also sets how often its charts refresh: short windows move quickly, so
 * they refresh more often, and a 7 d chart barely changes in a minute.
 */
export const TIME_WINDOW_IDS = ['15m', '1h', '6h', '24h', '7d'] as const;

export type TimeWindowId = (typeof TIME_WINDOW_IDS)[number];

export interface TimeWindow {
  id: TimeWindowId;
  /** Label on the picker. */
  label: string;
  /** Spoken label. */
  description: string;
  seconds: number;
  /** Auto-refresh interval for charts showing this window. */
  refreshMs: number;
}

export const TIME_WINDOWS: readonly TimeWindow[] = [
  { id: '15m', label: '15 m', description: 'Last 15 minutes', seconds: 15 * 60, refreshMs: 15_000 },
  { id: '1h', label: '1 h', description: 'Last hour', seconds: 60 * 60, refreshMs: 30_000 },
  { id: '6h', label: '6 h', description: 'Last 6 hours', seconds: 6 * 60 * 60, refreshMs: 60_000 },
  { id: '24h', label: '24 h', description: 'Last 24 hours', seconds: 24 * 60 * 60, refreshMs: 120_000 },
  { id: '7d', label: '7 d', description: 'Last 7 days', seconds: 7 * 24 * 60 * 60, refreshMs: 300_000 },
];

export const DEFAULT_TIME_WINDOW: TimeWindow = TIME_WINDOWS[1] as TimeWindow;

export function timeWindowById(id: string): TimeWindow {
  return TIME_WINDOWS.find((w) => w.id === id) ?? DEFAULT_TIME_WINDOW;
}

/** `from` and `to` for a window ending at `nowMs`. */
export function windowRange(window: TimeWindow, nowMs: number): { from: Date; to: Date } {
  return { from: new Date(nowMs - window.seconds * 1_000), to: new Date(nowMs) };
}

/** The most points one series should have: about one per 4 px of a 960 px chart. */
export const MAX_POINTS = 240;
const MIN_STEP_SECONDS = 15;

/**
 * `step` (seconds) to request for a window, so a series has at most MAX_POINTS points. Fewer points
 * draw faster and leave less to hover over; core's own default (range / 300) gives more.
 */
export function stepFor(window: TimeWindow): number {
  return stepForSeconds(window.seconds);
}

/** The same rule for a range given in seconds (a rollout's span, say). */
export function stepForSeconds(rangeSeconds: number): number {
  return Math.max(MIN_STEP_SECONDS, Math.ceil(Math.max(0, rangeSeconds) / MAX_POINTS));
}
