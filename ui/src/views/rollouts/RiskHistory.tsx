import { memo, useMemo } from 'react';

import type { RiskThresholds, RolloutRecommendation } from '../../api/types';
import type { ValueThreshold } from '../../components/charts/chartOptions';
import { SeriesPanel } from '../../components/charts/SeriesPanel';
import type { ChartSeries } from '../../components/charts/seriesModel';
import { formatTimestamp } from '../../lib/format';
import { formatRisk } from '../../lib/risk';
import { ACTION_STATE } from './rolloutModel';

const RISK_DOMAIN = [0, 1] as const;
const WINDOW = { description: 'Rollout window' } as const;

/** The rollout's own thresholds (`detail.thresholds`) as labelled context lines. */
function thresholdLines(thresholds: RiskThresholds): readonly ValueThreshold[] {
  return [
    { value: thresholds.investigate, label: `Investigate threshold (${formatRisk(thresholds.investigate)})` },
    { value: thresholds.pause, label: `Pause threshold (${formatRisk(thresholds.pause)})` },
  ];
}
const READY = { state: 'ready' } as const;

/** The history in text: the latest window, the highest risk, and how often the action changed. */
function summary(history: readonly RolloutRecommendation[]): string[] {
  const scored = history.filter((h) => h.ts);
  const last = scored.at(-1);
  if (!last) return [];
  const top = scored.reduce((a, b) => (b.risk > a.risk ? b : a));
  let changes = 0;
  for (let i = 1; i < scored.length; i += 1) if (scored[i]?.action !== scored[i - 1]?.action) changes += 1;
  return [
    `${scored.length} ${scored.length === 1 ? 'window' : 'windows'} scored. Latest risk ${formatRisk(last.risk)} (${ACTION_STATE[last.action].label}); highest ${formatRisk(top.risk)} at ${formatTimestamp(top.ts) ?? 'an unknown time'}. The action changed ${changes} ${changes === 1 ? 'time' : 'times'}.`,
  ];
}

/**
 * Each evaluated window's risk as an area, with the investigate and pause thresholds as labelled
 * context lines (docs/specs/ui-design.md, "Charts", risk over time).
 */
// memo: the history reference only changes when the rollout's data does.
export const RiskHistory = memo(function RiskHistory({
  history,
  thresholds,
}: {
  history: readonly RolloutRecommendation[];
  thresholds: RiskThresholds;
}) {
  const lines = useMemo(() => thresholdLines(thresholds), [thresholds]);
  const series = useMemo<ChartSeries[]>(
    () => [
      {
        name: 'Risk',
        points: history.flatMap((h) => {
          const date = h.ts ? new Date(h.ts) : null;
          return date && !Number.isNaN(date.getTime()) ? [{ date, value: h.risk }] : [];
        }),
      },
    ],
    [history],
  );
  const notes = useMemo(() => summary(history), [history]);
  return (
    <SeriesPanel
      title="Risk over time"
      description="Each evaluated window's weighted risk over the detections tied to this rollout, with the thresholds for investigate and pause."
      status={READY}
      series={series}
      unit="risk"
      window={WINDOW}
      domain={RISK_DOMAIN}
      valueThresholds={lines}
      area
      notes={notes}
      empty={{
        title: 'Not evaluated yet',
        body: 'No window has been scored for this rollout. Core needs the metrics store to score a rollout; the history starts with the first scored window.',
      }}
    />
  );
});
