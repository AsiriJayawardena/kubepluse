import { useCallback, useMemo } from 'react';

import type { Detection } from '../../api/detections';

import { useClusterSeries, useNodeSeries, useSeriesFeatures } from '../../api/hooks/series';
import type { TimeWindow } from '../../lib/timeWindow';
import { markersForFeatures, type DetectionMarker } from './detectionMarkers';
import { activeIntervals, toChartPoints, type ChartSeries, type Interval } from './seriesModel';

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

/** First and last sample time across the series, so markers outside the data are not drawn. */
function rangeOf(series: readonly ChartSeries[]): { from: Date; to: Date } | null {
  let from = Infinity;
  let to = -Infinity;
  for (const s of series) {
    const first = s.points[0]?.date.getTime();
    const last = s.points.at(-1)?.date.getTime();
    if (first !== undefined) from = Math.min(from, first);
    if (last !== undefined) to = Math.max(to, last);
  }
  return Number.isFinite(from) ? { from: new Date(from), to: new Date(to) } : null;
}

/**
 * Detection markers for a chart, rebuilt only when the detections list, the features or the series
 * data change. Never on a clock tick, so the memoized canvas is not redrawn.
 */
export function useDetectionMarkers(
  detections: readonly Detection[] | null | undefined,
  features: readonly string[],
  series: readonly ChartSeries[],
): DetectionMarker[] {
  return useMemo(() => markersForFeatures(detections, features, rangeOf(series)), [detections, features, series]);
}

/** The same array object while its items are unchanged, so it can sit in a dependency list. */
export function useStableList(items: readonly string[]): readonly string[] {
  const key = items.join('\u0000');
  return useMemo(() => (key === '' ? [] : key.split('\u0000')), [key]);
}
