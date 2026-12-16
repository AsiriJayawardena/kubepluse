/**
 * Chart cards wired to the series API: NodeSeriesChart (one node, one to four features) and
 * ClusterSeriesChart (one feature across nodes). Both turn the query states into the panel's
 * states, and show a note instead of a chart when the catalogue says a feature has no samples.
 */
import { useMemo } from 'react';

import type { Detection } from '../../api/detections';

import { useNodeSeriesSet } from '../../api/hooks/series';
import type { TimeWindow } from '../../lib/timeWindow';
import { SeriesPanel, type PanelStatus } from './SeriesPanel';
import { toChartPoints, type ChartSeries, type Interval, type MultipleOrder } from './seriesModel';
import { useClusterFeature, useDetectionMarkers, useFeatureInfo, useStableList } from './seriesHooks';

const refIds = new WeakMap<object, number>();
let nextRefId = 1;
/** A number that is the same for the same object, so data references can sit in a dependency key. */
function refId(value: object | undefined): number {
  if (!value) return 0;
  let id = refIds.get(value);
  if (id === undefined) refIds.set(value, (id = nextRefId++));
  return id;
}

export interface SeriesSpec {
  /** Catalogue feature, `probe_success:dns`. */
  feature: string;
  /** Series name in the legend and table. */
  name: string;
}

interface CommonProps {
  /** Detections to mark on charts whose feature a signal names. Pass a stable reference (query data). */
  detections?: readonly Detection[] | null;
  title: string;
  description?: string;
  window: TimeWindow;
  domain?: readonly [number, number];
}

function unavailableReason(title: string, features: readonly string[], description: string | null): string {
  return (
    `${title} is not available yet: the metrics store has no samples for ${features.join(', ')} from the last 5 minutes. ` +
    `${description ? `${description}. ` : ''}The chart appears once they are reported.`
  );
}

export interface NodeSeriesChartProps extends CommonProps {
  node: string;
  /** One to four features; each becomes a series. */
  specs: readonly SeriesSpec[];
  markers?: readonly Interval[];
}

export function NodeSeriesChart({ node, specs, markers, detections, title, description, window, domain }: NodeSeriesChartProps) {
  const info = useFeatureInfo();
  const usable = specs.filter((s) => info(s.feature).availability !== 'missing');
  const skipped = specs.filter((s) => info(s.feature).availability === 'missing');
  const results = useNodeSeriesSet(
    node,
    usable.map((s) => s.feature),
    window,
    usable.length > 0,
  );

  const names = usable.map((s) => s.name).join('|');
  // Rebuilt only when a response's data changes. TanStack's structural sharing keeps the same data
  // reference when a refetch returns identical data, so the chart is not redrawn for it.
  const dataRefs = results.map((r) => r.data);
  const refsKey = dataRefs.map(refId).join('|');
  const series = useMemo<ChartSeries[]>(
    () =>
      names === '' ? [] : names.split('|').map((name, i) => ({ name, points: toChartPoints(dataRefs[i]?.points ?? []) })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [names, refsKey],
  );
  const features = useStableList(usable.map((s) => s.feature));
  const detectionMarkers = useDetectionMarkers(detections, features, series);

  if (usable.length === 0) {
    return (
      <SeriesPanel
        title={title}
        description={description}
        status={{
          state: 'unavailable',
          reason: unavailableReason(
            title,
            specs.map((s) => s.feature),
            info(specs[0]?.feature ?? '').description,
          ),
        }}
        series={[]}
        unit={null}
        window={window}
      />
    );
  }

  const withData = results.filter((r) => r.data !== undefined);
  const firstError = results.find((r) => r.isError);
  let status: PanelStatus;
  if (withData.length === 0) {
    status = firstError ? { state: 'error', error: firstError.error } : { state: 'loading' };
  } else {
    const failedRefresh = results.find((r) => r.isError && r.data !== undefined);
    status = {
      state: 'ready',
      stale: failedRefresh ? { error: failedRefresh.error, updatedAt: failedRefresh.dataUpdatedAt } : undefined,
    };
  }

  const notes = [
    ...skipped.map((s) => `${s.name}: no samples in the last 5 minutes, so it is not drawn.`),
    ...usable.flatMap((s, i) =>
      results[i]?.isError && results[i]?.data === undefined && withData.length > 0
        ? [`${s.name}: could not be loaded from the metrics store.`]
        : [],
    ),
  ];

  return (
    <SeriesPanel
      title={title}
      description={description}
      status={status}
      series={series}
      unit={withData[0]?.data?.unit ?? null}
      window={window}
      domain={domain}
      markers={markers}
      detections={detectionMarkers}
      notes={notes}
    />
  );
}

export interface ClusterSeriesChartProps extends CommonProps {
  feature: string;
  /** Which nodes lead when there are more than four. */
  order?: MultipleOrder;
}

export function ClusterSeriesChart({ feature, order, detections, title, description, window, domain }: ClusterSeriesChartProps) {
  const { query, info } = useClusterFeature(feature, window);
  const data = query.data;
  const series = useMemo<ChartSeries[]>(
    () => (data ? data.series.map((s) => ({ name: s.node, points: toChartPoints(s.points) })) : []),
    [data],
  );
  const features = useStableList([feature]);
  const detectionMarkers = useDetectionMarkers(detections, features, series);

  if (info.availability === 'missing') {
    return (
      <SeriesPanel
        title={title}
        description={description}
        status={{ state: 'unavailable', reason: unavailableReason(title, [feature], info.description) }}
        series={[]}
        unit={null}
        window={window}
      />
    );
  }

  const status: PanelStatus = data
    ? { state: 'ready', stale: query.isError ? { error: query.error, updatedAt: query.dataUpdatedAt } : undefined }
    : query.isError
      ? { state: 'error', error: query.error }
      : { state: 'loading' };

  return (
    <SeriesPanel
      title={title}
      description={description}
      status={status}
      series={series}
      unit={data?.unit ?? null}
      window={window}
      domain={domain}
      order={order}
      detections={detectionMarkers}
    />
  );
}
