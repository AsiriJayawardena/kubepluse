/**
 * Stored Kubernetes Events (`/api/v1/events`, docs/specs/api.md "Events"). Core sends no SSE type
 * for Events (they are too frequent), so these poll; an episode grows while it recurs, so a stored
 * Event is never treated as final.
 */
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';

import { apiGet } from '../client';
import { queryKeys } from '../queryKeys';
import type { KubeEvent } from '../types';
import { toRfc3339 } from './index';

export type EventTypeFilter = 'Normal' | 'Warning' | 'all';

export interface EventFilters {
  /** An exact object key, such as `/Pod/shop/web-1` or `/Node//worker-2`. */
  object?: string;
  namespace?: string;
  kind?: string;
  type?: EventTypeFilter;
  /** Window size, ending now. */
  windowHours?: number;
}

export const EVENTS_POLL_MS = 30_000;
const PAGE = 50;

/** A page of stored Events, newest first, with cursor paging (`fetchNextPage`). */
export function useEvents(filters: EventFilters, { enabled = true, pageSize = PAGE }: { enabled?: boolean; pageSize?: number } = {}) {
  return useInfiniteQuery({
    queryKey: queryKeys.events.list({ ...filters, pageSize }),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/events', {
        query: {
          // `from` is computed when the page is fetched, so a refetch moves the window forward.
          from: filters.windowHours ? toRfc3339(new Date(Date.now() - filters.windowHours * 3_600_000)) : undefined,
          object: filters.object,
          namespace: filters.namespace,
          kind: filters.kind,
          type: filters.type,
          limit: pageSize,
          cursor: pageParam ?? undefined,
        },
        signal,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    enabled,
    staleTime: 15_000,
    refetchInterval: EVENTS_POLL_MS,
  });
}

/**
 * One stored Event, for an incident's `event` triggers. A 404 is an answer, not a failure: retention
 * removed the Event (`collection.events.retentionDays`); the client's default retry skips every 4xx.
 */
export function useEvent(id: string) {
  return useQuery<KubeEvent>({
    queryKey: queryKeys.events.detail(id),
    queryFn: ({ signal }) => apiGet('/api/v1/events/{event_id}', { params: { event_id: id }, signal }),
    enabled: id !== '',
    staleTime: 60_000,
  });
}
