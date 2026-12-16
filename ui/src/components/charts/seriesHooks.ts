import { useCallback, useMemo } from 'react';

import { useClusterSeries, useNodeSeries, useSeriesFeatures } from '../../api/hooks/series';
import type { TimeWindow } from '../../lib/timeWindow';
import { activeIntervals, toChartPoints, type Interval } from './seriesModel';

export type Availability = 'available' | 'missing' | 'unknown';

export interface FeatureInfo {
  availability: Availability;
  description: string | null;
}

/**
 * Looks a feature up in the catalogue. While the catalogue loads, or when it fails (the store is
 * down), availability is `unknown`: the chart then tries its own request and shows its own error.
 */
export function useFeatureInfo(): (feature: string) => FeatureInfo {
  const { data } = useSeriesFeatures();
  return useCallback(
    (feature: string) => {
      const item = data?.items.find((i) => i.feature === feature);
      const availability: Availability =
        item?.availability === 'missing' ? 'missing' : item?.availability === 'available' ? 'available' : 'unknown';
      return { availability, description: item?.description ?? null };
    },
    [data],
  );
}

/**
 * The node's upgrade windows in the chart window, from the `upgrade_window` series. Quietly empty
 * when the feature is missing or fails: markers are an extra, never a reason to hide a chart.
 */
export function useUpgradeMarkers(node: string, window: TimeWindow): Interval[] {
  const info = useFeatureInfo();
  const enabled = info('upgrade_window').availability !== 'missing';
  const { data } = useNodeSeries(node, 'upgrade_window', window, enabled);
  return useMemo(() => (data ? activeIntervals(toChartPoints(data.points)) : []), [data]);
}

/** The cluster-wide series for one feature, used by the overview. */
export function useClusterFeature(feature: string, window: TimeWindow) {
  const info = useFeatureInfo();
  const featureInfo = info(feature);
  const query = useClusterSeries(feature, window, featureInfo.availability !== 'missing');
  return { query, info: featureInfo };
}
