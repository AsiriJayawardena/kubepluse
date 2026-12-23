import type { Detection } from '../../api/detections';
import { formatTimestamp } from '../../lib/format';

/** Minutes between the window's end (`ts`) and the scoring (`evaluated_at`); null when unknown. */
export function lateDelayMinutes(d: Pick<Detection, 'ts' | 'evaluated_at'>): number | null {
  if (!d.evaluated_at) return null;
  const ms = new Date(d.evaluated_at).getTime() - new Date(d.ts).getTime();
  if (!Number.isFinite(ms)) return null;
  return Math.max(0, Math.round(ms / 60_000));
}

/** `5 min`, or `less than a minute`. */
export function delayText(minutes: number): string {
  return minutes < 1 ? 'less than a minute' : `${minutes} min`;
}

/** The late tag's tooltip: when it was scored and how long after its window. */
export function lateTooltip(d: Pick<Detection, 'ts' | 'evaluated_at'>): string {
  const at = formatTimestamp(d.evaluated_at);
  const minutes = lateDelayMinutes(d);
  if (!at || minutes === null) return 'Scored after its window, once the metrics store was reachable again';
  return `Scored at ${at}, ${delayText(minutes)} after the window, once the metrics store was reachable again`;
}

/** The note beside a signal whose value came from the node's NodeReport. */
export const NODE_REPORT_NOTE = 'from NodeReport (no metrics-store sample)';
