/**
 * Display formats. Absolute times are UTC, like the API and kubectl, so they read the same for
 * everyone looking at one cluster; relative times use the browser clock.
 */

/** `2026-12-15 13:47:49 UTC`; null for a missing or unparsable value. */
export function formatTimestamp(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return `${date.toISOString().slice(0, 19).replace('T', ' ')} UTC`;
}

/** `45 s`, `3 min`, `5 h`, `2 d` (whole units, rounded down). */
export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3_600) return `${Math.floor(s / 60)} min`;
  if (s < 86_400) return `${Math.floor(s / 3_600)} h`;
  return `${Math.floor(s / 86_400)} d`;
}

/** `7 s ago`, `3 min ago`; `just now` under a second (or when the clocks disagree slightly). */
export function formatRelative(iso: string | null | undefined, nowMs: number): string | null {
  if (!iso) return null;
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return null;
  const seconds = (nowMs - then) / 1_000;
  if (seconds < 1) return 'just now';
  return `${formatDuration(seconds)} ago`;
}

/** A ratio in [0, 1] as a percentage: `100%`, `98%`, `99.5%`. */
export function formatPercent(ratio: number): string {
  const pct = Math.round(ratio * 1_000) / 10;
  return `${Number.isInteger(pct) ? pct.toFixed(0) : pct.toFixed(1)}%`;
}

/** `1 pod`, `1,200 pods`. */
export function count(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString('en')} ${n === 1 ? one : many}`;
}

/** `v1.31.2` or `1.31` → minor 31 (major 1 only); null otherwise. */
export function minorOf(version: string | null | undefined): number | null {
  const match = /^v?1\.(\d+)(?:\.|$|-|\+)/.exec(version ?? '');
  return match?.[1] ? Number(match[1]) : null;
}
