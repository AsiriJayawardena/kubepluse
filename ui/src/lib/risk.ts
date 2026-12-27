/**
 * Risk bands for detections (docs/specs/api.md): 0.3 to 0.6 is low, 0.6 to 0.8 `investigate`, 0.8
 * and above high (`pause`). The two thresholds are core's `intelligence.runtime.thresholds`
 * defaults; the dashboard shows the band core's numbers fall into.
 */
export type RiskBand = 'low' | 'investigate' | 'high';

export const RISK_FLOOR = 0.3;
export const INVESTIGATE_RISK = 0.6;
export const PAUSE_RISK = 0.8;

export function riskBand(risk: number): RiskBand {
  if (risk >= PAUSE_RISK) return 'high';
  if (risk >= INVESTIGATE_RISK) return 'investigate';
  return 'low';
}

export const RISK_BAND_LABEL: Readonly<Record<RiskBand, string>> = {
  low: 'Low',
  investigate: 'Investigate',
  high: 'High',
};

/** `0.84`: two decimals, the way the detectors report it. */
export function formatRisk(risk: number): string {
  return risk.toFixed(2);
}

/** `risk 0.84` in a detection's timeline title: the timeline item has no risk field of its own. */
export function riskFromTitle(title: string): number | null {
  const match = /risk (\d(?:\.\d+)?)/.exec(title);
  return match?.[1] ? Number(match[1]) : null;
}
