/**
 * Detections as chart markers. A detection is drawn on a chart when one of its contributing
 * signals names that chart's catalogue feature in `series_feature` (docs/specs/api.md,
 * "Detections"). Signals with a null `series_feature` (node_ready, agent_silent, pending_pods)
 * have no chart and appear only in the detections list.
 */
import type { Detection } from '../../api/detections';
import { formatRisk, RISK_BAND_LABEL, riskBand, type RiskBand } from '../../lib/risk';

export interface DetectionMarker {
  id: string;
  ts: Date;
  risk: number;
  band: RiskBand;
  /** The node, for filtering small multiples. */
  entity: string;
  /** Short text on the line: detector, band and risk. */
  label: string;
  /** Tooltip text: the detector's explanation. */
  detail: string;
}

export const DETECTOR_LABEL: Readonly<Record<string, string>> = {
  rules: 'Rules',
  'holt-winters': 'Holt-Winters',
  // The rollout modes' methods (data-formats §5): step mode and cohort mode.
  'mean-shift': 'Mean shift',
  did: 'Difference-in-differences',
};

/** Most markers on one chart, newest kept, so a noisy node stays readable. */
export const MAX_DETECTION_MARKERS = 12;

export function detectionLabel(d: Pick<Detection, 'detector' | 'risk'>): string {
  return `${DETECTOR_LABEL[d.detector] ?? d.detector}: ${RISK_BAND_LABEL[riskBand(d.risk)].toLowerCase()} risk ${formatRisk(d.risk)}`;
}

/**
 * Markers for the detections that feed one of `features`, inside the data's own time range (a
 * marker outside it would stretch the chart's axis). Ascending by time. Pure: the same inputs give
 * an equal result, and callers memoize it on the detections and series data references.
 */
export function markersForFeatures(
  detections: readonly Detection[] | null | undefined,
  features: readonly string[],
  range: { from: Date; to: Date } | null,
): DetectionMarker[] {
  if (!detections || !range) return [];
  const wanted = new Set(features);
  const out: DetectionMarker[] = [];
  for (const d of detections) {
    if (!d.contributing_signals.some((s) => s.series_feature != null && wanted.has(s.series_feature))) continue;
    const ts = new Date(d.ts);
    if (Number.isNaN(ts.getTime()) || ts < range.from || ts > range.to) continue;
    out.push({
      id: d.id,
      ts,
      risk: d.risk,
      band: riskBand(d.risk),
      entity: d.entity,
      label: detectionLabel(d),
      detail: d.explanation,
    });
  }
  return out.sort((a, b) => b.ts.getTime() - a.ts.getTime()).slice(0, MAX_DETECTION_MARKERS).reverse();
}
