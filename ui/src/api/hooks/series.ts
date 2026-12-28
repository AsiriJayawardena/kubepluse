/**
 * Query hooks for the metric series endpoints (docs/specs/api.md, "Series catalogue"). A client
 * names a feature and a window; core owns the PromQL. The metrics store never gates readiness, so
 * these queries can fail (501, 502, 503) while the rest of the dashboard works.
 *
 * `from` and `to` are computed when each request is made, so a refresh moves the window forward.
 * The window id is part of the query key: changing the window refetches. Each window sets its own
 * refresh interval (src/lib/timeWindow.ts). SSE has no series events, so charts poll.
 */
import { useQueries, useQuery } from '@tanstack/react-query';

import { apiGet, isApiError } from '../client';
import { queryKeys } from '../queryKeys';
import type { TimeWindow } from '../../lib/timeWindow';
import { stepFor, windowRange } from '../../lib/timeWindow';
import { toRfc3339 } from './index';

/** 501 means no metrics store is configured: it won't change until the install does, so stop polling. */
function refreshInterval(window: TimeWindow) {
  return (query: { state: { error: unknown } }): number | false =>
    isApiError(query.state.error) && query.state.error.status === 501 ? false : window.refreshMs;
}

function rangeQuery(window: TimeWindow) {
  const { from, to } = windowRange(window, Date.now());
  return { from: toRfc3339(from), to: toRfc3339(to), step: String(stepFor(window)) };
}

/** One node's series for a catalogue feature. */
export function nodeSeriesOptions(node: string, feature: string, window: TimeWindow, enabled = true) {
  return {
    queryKey: queryKeys.series.node(node, feature, window.id),
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      apiGet('/api/v1/nodes/{name}/series', { params: { name: node }, query: { feature, ...rangeQuery(window) }, signal }),
    enabled: enabled && node !== '',
    staleTime: Math.min(window.refreshMs, 30_000),
    refetchInterval: refreshInterval(window),
  };
}

export function useNodeSeries(node: string, feature: string, window: TimeWindow, enabled = true) {
  return useQuery(nodeSeriesOptions(node, feature, window, enabled));
}

/** Several features of one node, one query each (the probe-success chart draws four). */
export function useNodeSeriesSet(node: string, features: readonly string[], window: TimeWindow, enabled = true) {
  return useQueries({ queries: features.map((feature) => nodeSeriesOptions(node, feature, window, enabled)) });
}

/** One feature for every node (the overview's charts). */
export function useClusterSeries(feature: string, window: TimeWindow, enabled = true) {
  return useQuery({
    queryKey: queryKeys.series.cluster(feature, window.id),
    queryFn: ({ signal }) => apiGet('/api/v1/series', { query: { feature, ...rangeQuery(window) }, signal }),
    enabled,
    staleTime: Math.min(window.refreshMs, 30_000),
    refetchInterval: refreshInterval(window),
  });
}

/**
 * The catalogue with each feature's availability. Core re-checks hourly, and every minute until a
 * new install has its data, so the page asks again while something is missing. A failure here (the store is down, say) leaves availability unknown, and the charts
 * show their own error states.
 */
export function useSeriesFeatures() {
  return useQuery({
    queryKey: queryKeys.series.features(),
    queryFn: ({ signal }) => apiGet('/api/v1/series/features', { signal }),
    staleTime: 5 * 60_000,
    refetchInterval: ({ state }) => (state.data?.items.every((f) => f.availability === 'available') ? false : 60_000),
  });
}
