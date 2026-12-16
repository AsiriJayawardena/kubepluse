/**
 * Detections list (`GET /api/v1/detections`, docs/specs/api.md), newest first with cursor paging.
 * `detection.created` over SSE invalidates `detections` (src/sse/invalidation.ts), so lists stay
 * current without polling; the series queries are never touched.
 */
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';

import { apiGet } from '../client';
import { queryKeys } from '../queryKeys';

export interface DetectionFilters {
  entity_kind?: string;
  entity?: string;
  feature?: string;
  detector?: string;
  min_risk?: number;
  /** Window size in hours, ending now. Core's default is 24. */
  windowHours?: number;
}

const PAGE = 50;

function toQuery(filters: DetectionFilters, cursor: string | null) {
  const { windowHours, ...rest } = filters;
  return {
    ...rest,
    from: windowHours ? new Date(Date.now() - windowHours * 3_600_000).toISOString().replace(/\.\d{3}Z$/, 'Z') : undefined,
    limit: PAGE,
    cursor: cursor ?? undefined,
  };
}

export function useDetections(filters: DetectionFilters, enabled = true) {
  return useInfiniteQuery({
    queryKey: queryKeys.detections.list(filters),
    queryFn: ({ pageParam, signal }) => apiGet('/api/v1/detections', { query: toQuery(filters, pageParam), signal }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    enabled,
    staleTime: 30_000,
  });
}

/**
 * Detections for chart markers over a window: one page, newest first. The data reference stays the
 * same when a refetch returns identical data, so the markers built from it are not rebuilt.
 */
export function useDetectionFeed(windowHours: number, enabled = true) {
  return useQuery({
    queryKey: queryKeys.detections.feed(windowHours),
    queryFn: async ({ signal }) => (await apiGet('/api/v1/detections', { query: toQuery({ windowHours }, null), signal })).items,
    enabled,
    staleTime: 30_000,
  });
}
