/**
 * Incidents (`/api/v1/incidents`, docs/specs/api.md "Incidents"). SSE `incident.*` invalidates
 * `incidents` (src/sse/invalidation.ts). Core refreshes an open incident's `last_signal_at` at every
 * evaluation without sending an event, so open lists and an open incident also poll as a fallback.
 */
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';

import { apiGet } from '../client';
import { queryKeys } from '../queryKeys';
import type { IncidentEntityKind, IncidentSeverity, IncidentType } from '../types';

export type IncidentStateFilter = 'open' | 'resolved' | 'all';

export interface IncidentFilters {
  state?: IncidentStateFilter;
  /** One type, or all when absent. */
  type?: IncidentType;
  /** Severities to include; empty or absent means all. */
  severity?: readonly IncidentSeverity[];
  /** Exact namespace; `""` selects the entities without one (nodes and the cluster). */
  namespace?: string;
  entity_kind?: IncidentEntityKind;
  /** An exact entity key: `apps/Deployment/shop/web`, `/Node//worker-2` or `cluster`. */
  entity?: string;
  /** true: only incidents during planned maintenance; false: only those without; absent: both. */
  maintenance?: boolean;
}

const PAGE = 25;
/** `last_signal_at` moves every evaluation (15 s) without an SSE event. */
export const OPEN_INCIDENT_POLL_MS = 30_000;

/** Incidents, newest opened first, filtered by core, with cursor paging. */
export function useIncidents(filters: IncidentFilters, { enabled = true, pageSize = PAGE }: { enabled?: boolean; pageSize?: number } = {}) {
  return useInfiniteQuery({
    queryKey: queryKeys.incidents.list({ ...filters, pageSize }),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/incidents', {
        query: {
          state: filters.state,
          type: filters.type,
          severity: filters.severity && filters.severity.length > 0 ? filters.severity.join(',') : undefined,
          // "" is sent as `namespace=`: the entities without a namespace.
          namespace: filters.namespace,
          entity_kind: filters.entity_kind,
          entity: filters.entity,
          maintenance: filters.maintenance === undefined ? undefined : String(filters.maintenance),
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
    refetchInterval: filters.state === 'resolved' ? false : OPEN_INCIDENT_POLL_MS,
  });
}

/** One incident with its triggers, linked changes (each with a rollback proposal) and its own timeline. */
export function useIncident(id: string) {
  return useQuery({
    queryKey: queryKeys.incidents.detail(id),
    queryFn: ({ signal }) => apiGet('/api/v1/incidents/{incident_id}', { params: { incident_id: id }, signal }),
    enabled: id !== '',
    staleTime: 15_000,
    refetchInterval: (query) => (query.state.data?.state === 'open' ? OPEN_INCIDENT_POLL_MS : false),
  });
}
