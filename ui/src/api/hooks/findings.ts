/**
 * Findings list (`GET /api/v1/findings`, docs/specs/api.md): newest first, filtered on the server,
 * with cursor paging. `finding.*` over SSE invalidates `findings` (src/sse/invalidation.ts).
 */
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';

import { apiGet } from '../client';
import { queryKeys } from '../queryKeys';
import type { Severity } from '../types';

export interface FindingListFilters {
  /** Severities to include; empty or absent means all. */
  severity?: readonly Severity[];
  status?: 'open' | 'resolved' | 'all';
  /** `""` selects cluster-scoped objects. */
  namespace?: string;
  kind?: string;
}

const PAGE = 50;

export function useFindings(filters: FindingListFilters) {
  return useInfiniteQuery({
    queryKey: queryKeys.findings.list(filters),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/findings', {
        query: {
          severity: filters.severity && filters.severity.length > 0 ? [...filters.severity] : undefined,
          status: filters.status,
          namespace: filters.namespace,
          kind: filters.kind || undefined,
          limit: PAGE,
          cursor: pageParam ?? undefined,
        },
        signal,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}
