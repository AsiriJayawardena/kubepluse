/**
 * Workloads from core's cluster cache (docs/specs/api.md, "Workloads"). `finding.*`, `incident.*`
 * and `change.recorded` invalidate `workloads` (src/sse/invalidation.ts); pod and replica counts
 * have no event, so the queries also poll.
 */
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';

import { apiGet } from '../client';
import { queryKeys } from '../queryKeys';
import type { WorkloadKind } from '../types';

export interface WorkloadFilters {
  /** Exact namespace. */
  namespace?: string;
  /** One kind, or several comma-separated (core answers 400 for an unknown one). */
  kind?: string;
}

const PAGE = 50;

export function useWorkloads(filters: WorkloadFilters, { pageSize = PAGE }: { pageSize?: number } = {}) {
  return useInfiniteQuery({
    queryKey: queryKeys.workloads.list({ ...filters, pageSize }),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/workloads', {
        query: { namespace: filters.namespace || undefined, kind: filters.kind || undefined, limit: pageSize, cursor: pageParam ?? undefined },
        signal,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
}

/** One workload with its pods, conditions and selector. A 404 means the cache does not hold it. */
export function useWorkload(namespace: string, kind: string, name: string) {
  return useQuery({
    queryKey: queryKeys.workloads.detail(namespace, kind, name),
    queryFn: ({ signal }) => apiGet('/api/v1/workloads/{namespace}/{kind}/{name}', { params: { namespace, kind: kind as WorkloadKind, name }, signal }),
    enabled: namespace !== '' && kind !== '' && name !== '',
    staleTime: 10_000,
    refetchInterval: 15_000,
    retry: false,
  });
}
