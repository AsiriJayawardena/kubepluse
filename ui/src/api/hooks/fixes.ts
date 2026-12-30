/**
 * Approved fixes (docs/specs/api.md, "Fixes"; ADR-0011). SSE `fix.updated` invalidates every `fixes`
 * query (src/sse/invalidation.ts), and a fix that core is working on also polls, faster while the live
 * stream is down. `useFixDecision` sends what a person decides. Only the approval panel sends an approval
 * (views/fixes/ApprovalPanel.tsx), with the plan the person saw.
 */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useLiveStatus } from '../../sse/live';
import { useWriteAccess } from '../access';
import { apiGet, apiPost, isApiError } from '../client';
import { queryKeys } from '../queryKeys';
import type { FixState } from '../types';

const POLL_MS = 3_000;
const LIVE_POLL_MS = 15_000;
const PAGE = 25;

/** States in which something happens without a person. */
const WORKING: ReadonlySet<FixState> = new Set(['planning', 'choosing', 'checking', 'applying', 'verifying', 'undoing']);

export function isWorking(state: FixState | undefined): boolean {
  return state !== undefined && WORKING.has(state);
}

/** Whether fixing is possible now, and what may be changed. */
export function useFixPolicy() {
  return useQuery({
    queryKey: queryKeys.fixes.policy(),
    queryFn: ({ signal }) => apiGet('/api/v1/fix-policy', { signal }),
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}

export function useFix(id: string | null) {
  const { status } = useLiveStatus();
  const pollMs = status === 'live' ? LIVE_POLL_MS : POLL_MS;
  return useQuery({
    queryKey: queryKeys.fixes.detail(id ?? ''),
    queryFn: ({ signal }) => apiGet('/api/v1/fixes/{fix_id}', { params: { fix_id: id ?? '' }, signal }),
    enabled: id !== null && id !== '',
    staleTime: 15_000,
    refetchInterval: (query) => (isWorking(query.state.data?.state) ? pollMs : false),
  });
}

export interface FixFilters {
  states?: readonly FixState[];
  finding?: string;
  incident?: string;
}

/** Fixes, newest first, with cursor paging. */
export function useFixes(filters: FixFilters, { pageSize = PAGE, enabled = true }: { pageSize?: number; enabled?: boolean } = {}) {
  return useInfiniteQuery({
    queryKey: queryKeys.fixes.list({ ...filters, pageSize }),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/fixes', {
        query: {
          state: filters.states?.join(','),
          finding: filters.finding,
          incident: filters.incident,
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
    refetchInterval: 30_000,
  });
}

/** Asks core to plan a fix for a finding or an incident. Nothing is changed. 202 `{id}`. */
export function useAskForFix(type: 'finding' | 'incident', id: string) {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: () =>
      type === 'finding'
        ? apiPost('/api/v1/findings/{finding_id}/fixes', { model: true }, { params: { finding_id: id } })
        : apiPost('/api/v1/incidents/{incident_id}/fixes', { model: true }, { params: { incident_id: id } }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: queryKeys.fixes.all }),
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
    },
  });
}

export type FixDecision =
  | { what: 'approve'; plan_hash: string; candidate_id: string; stated_name: string }
  | { what: 'reject'; reason: string }
  | { what: 'undo' }
  | { what: 'keep' }
  | { what: 'acknowledge'; stated_name: string };

/** These two take no body. */
const NOTHING = undefined as never;

/** What a person decides about one fix. The answer is the fix as it is then. */
export function useFixDecision(id: string) {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: (decision: FixDecision) => {
      const to = { params: { fix_id: id } };
      switch (decision.what) {
        case 'approve': {
          const { plan_hash, candidate_id, stated_name } = decision;
          return apiPost('/api/v1/fixes/{fix_id}/approve', { plan_hash, candidate_id, stated_name }, to);
        }
        case 'reject':
          return apiPost('/api/v1/fixes/{fix_id}/reject', { reason: decision.reason }, to);
        case 'undo':
          return apiPost('/api/v1/fixes/{fix_id}/undo', NOTHING, to);
        case 'keep':
          return apiPost('/api/v1/fixes/{fix_id}/keep', NOTHING, to);
        case 'acknowledge':
          return apiPost('/api/v1/fixes/{fix_id}/acknowledge', { stated_name: decision.stated_name }, to);
      }
    },
    onSuccess: (fix) => {
      queryClient.setQueryData(queryKeys.fixes.detail(id), fix);
      void queryClient.invalidateQueries({ queryKey: queryKeys.fixes.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.overview });
    },
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
      // A refusal often means that the page shows an old state.
      void queryClient.invalidateQueries({ queryKey: queryKeys.fixes.all });
    },
  });
}
