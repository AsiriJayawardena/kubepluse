/**
 * Remediation jobs ("Suggest a fix") and the audit log (docs/specs/api.md, "Remediation jobs").
 * Job state arrives live over SSE `remediation.updated`, which invalidates `remediations` and
 * `findings` (src/sse/invalidation.ts); active jobs also poll as a fallback while the stream is down.
 * Nothing here applies a change to a cluster: a suggestion is advice.
 */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useWriteAccess } from '../access';
import { apiGet, apiPost, isApiError } from '../client';
import { queryKeys } from '../queryKeys';
import type { Remediation } from '../types';

const ACTIVE_POLL_MS = 3_000;

export function isActiveJob(state: Remediation['state'] | undefined): boolean {
  return state === 'queued' || state === 'running';
}

/** One job. Polls while it is queued or running, as well as listening for SSE. */
export function useRemediation(id: string | null, enabled = true) {
  return useQuery({
    queryKey: queryKeys.remediations.detail(id ?? ''),
    queryFn: ({ signal }) => apiGet('/api/v1/remediations/{remediation_id}', { params: { remediation_id: id ?? '' }, signal }),
    enabled: enabled && id !== null && id !== '',
    staleTime: 30_000,
    refetchInterval: (query) => (isActiveJob(query.state.data?.state) ? ACTIVE_POLL_MS : false),
  });
}

/**
 * POST /api/v1/findings/{id}/remediations with `{grounded: true}`: 202 `{id}`. A 403
 * `writes-disabled` marks writes as disabled for the session. Refusals stay on the mutation's
 * `error` for the view to explain (views/findings/remediationErrors.ts).
 */
export function useRequestRemediation(findingId: string) {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: () =>
      apiPost('/api/v1/findings/{finding_id}/remediations', { grounded: true }, { params: { finding_id: findingId } }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.findings.detail(findingId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.remediations.all });
    },
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
    },
  });
}

export interface AuditParams {
  /** `provider_call`, `action` or both (comma-separated). */
  type: string;
  /** Window size in hours, ending now; null for everything retained. */
  windowHours: number | null;
}

const AUDIT_PAGE = 50;

export function useAudit(params: AuditParams) {
  return useInfiniteQuery({
    queryKey: queryKeys.audit.list(params),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/audit', {
        query: {
          type: params.type,
          from: params.windowHours === null ? undefined : new Date(Date.now() - params.windowHours * 3_600_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
          limit: AUDIT_PAGE,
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
