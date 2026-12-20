import { Select, SelectItem, SelectItemGroup } from '@carbon/react';
import { memo, useMemo, useState } from 'react';

import type { Detection } from '../../api/detections';
import { useRolloutCohorts } from '../../api/hooks/rollouts';
import { useSeriesFeatures } from '../../api/hooks/series';
import type { RolloutDetail } from '../../api/types';
import { failureRateFeature, groupFeatures, PROBES } from '../../components/charts/featureGroups';
import { SeriesPanel, type PanelStatus } from '../../components/charts/SeriesPanel';
import { useDetectionMarkers, useFeatureInfo, useStableList } from '../../components/charts/seriesHooks';
import { cohortColorScale } from '../../theme/palette';
import { cohortChartSeries, DEFAULT_COHORT_FEATURE, seriesRange, stepMarkers, suggestedFeature } from './rolloutModel';

const RATIO_DOMAIN = [0, 1] as const;
const WINDOW = { description: 'Rollout window' } as const;

/** Catalogue features to offer when the catalogue can't be read (the metrics store is down, say). */
const FALLBACK_FEATURES: readonly string[] = [
  'probe_success:cross_node_pod',
  'probe_success:cross_node_host',
  'probe_success:dns',
  'probe_success:large_payload',
  ...PROBES.map((p) => failureRateFeature(p.id)),
  'probe_latency_p95',
  'node_cpu',
  'node_memory',
  'pod_restarts',
];

function nodesText(nodes: readonly string[]): string {
  if (nodes.length === 0) return 'no nodes';
  return `${nodes.join(', ')} (${nodes.length} ${nodes.length === 1 ? 'node' : 'nodes'})`;
}

export interface CohortComparisonProps {
  rollout: RolloutDetail;
  /** The recommendation's reason detections: they choose the first feature and are marked. Stable reference. */
  reasons: readonly Detection[];
}

/**
 * Upgraded vs pending nodes for one catalogue feature: the median of each cohort per timestamp,
 * with the rollout's steps marked (docs/specs/ui-design.md, "Charts", cohort chart). The feature
 * starts as the top reason detection's, else pod-to-pod probe success. The metrics store failing
 * shows the chart's notice; the rest of the page is unaffected.
 */
// memo: the page clock re-renders the parent every few seconds; the chart must not follow.
export const CohortComparison = memo(function CohortComparison({ rollout, reasons }: CohortComparisonProps) {
  const [chosen, setChosen] = useState<string | null>(null);
  const suggested = suggestedFeature(reasons);
  const feature = chosen ?? suggested ?? DEFAULT_COHORT_FEATURE;
  const catalogue = useSeriesFeatures();
  const info = useFeatureInfo()(feature);
  const query = useRolloutCohorts(rollout, feature, info.availability !== 'missing');
  const data = query.data;

  const series = useMemo(() => (data ? cohortChartSeries(data) : []), [data]);
  const currentStepId = rollout.current_step && !rollout.current_step.ts_end ? rollout.current_step.id : null;
  const steps = useMemo(() => (data ? stepMarkers(data.steps, currentStepId, seriesRange(series)) : []), [data, currentStepId, series]);
  const features = useStableList([feature]);
  const markers = useDetectionMarkers(reasons, features, series);

  const options = catalogue.data?.items.filter((i) => i.feature !== 'upgrade_window').map((i) => i.feature) ?? [...FALLBACK_FEATURES];
  if (!options.includes(feature)) options.unshift(feature);

  let status: PanelStatus;
  if (info.availability === 'missing') {
    status = {
      state: 'unavailable',
      reason: `Not available yet: the metrics store has no samples for ${feature} from the last 5 minutes.${info.description ? ` ${info.description}.` : ''} Choose another feature, or wait for it to be reported.`,
    };
  } else if (data) {
    status = { state: 'ready', stale: query.isError ? { error: query.error, updatedAt: query.dataUpdatedAt } : undefined };
  } else if (query.isError) {
    status = { state: 'error', error: query.error };
  } else {
    status = { state: 'loading' };
  }

  const notes = data
    ? [
        `Upgraded: ${nodesText(data.series.find((s) => s.cohort === 'upgraded')?.nodes ?? [])}. Pending: ${nodesText(data.series.find((s) => s.cohort === 'pending')?.nodes ?? [])}. Each line is the median over the cohort's nodes that have a sample.`,
      ]
    : [];

  return (
    <div className="kp-cohorts">
      <div className="kp-chart-toolbar kp-cohorts__toolbar">
        <Select
          id="kp-cohort-feature"
          labelText="Feature"
          size="sm"
          value={feature}
          onChange={(e) => setChosen(e.target.value)}
          helperText={
            chosen === null && suggested ? 'Chosen from the recommendation’s top reason.' : 'A series from the metrics catalogue.'
          }
        >
          {groupFeatures(options).map((group) => (
            <SelectItemGroup key={group.label} label={group.label}>
              {group.features.map((f) => (
                <SelectItem key={f} value={f} text={f} />
              ))}
            </SelectItemGroup>
          ))}
        </Select>
      </div>
      <SeriesPanel
        title="Upgraded vs pending"
        description={`${feature}: the upgraded cohort against the pending one, from before the rollout started. Step starts are marked.`}
        status={status}
        series={series}
        unit={data?.unit ?? null}
        window={WINDOW}
        domain={data?.unit === 'ratio' ? RATIO_DOMAIN : undefined}
        colorsFor={cohortColorScale}
        steps={steps}
        detections={markers}
        notes={notes}
        empty={{
          title: 'No samples for either cohort',
          body: `The metrics store has no samples of ${feature} for this rollout's nodes in its window.`,
        }}
      />
    </div>
  );
});
