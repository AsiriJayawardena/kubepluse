/**
 * Incident analyses ("Explain with AI"; docs/specs/api.md "Incident analyses"). A job's state arrives
 * over SSE `analysis.updated`, which invalidates that job, the incidents and the overview
 * (src/sse/invalidation.ts). While a job is queued or running it also polls: every 3 s while the
 * live stream is not Live (the fallback), and every 15 s while it is (in case an event was missed).
 * Nothing here applies a change to a cluster: an analysis is advice.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useLiveStatus } from '../../sse/live';
import { useWriteAccess } from '../access';
import { apiGet, apiPost, isApiError } from '../client';
import { queryKeys } from '../queryKeys';
import type { AnalysisJobState } from '../types';

/** Poll interval of an active job while the live stream is down or connecting. */
export const ANALYSIS_POLL_MS = 3_000;
/** Poll interval of an active job while the live stream is up (SSE does the work). */
export const ANALYSIS_LIVE_POLL_MS = 15_000;

export function isActiveAnalysis(state: AnalysisJobState | undefined): boolean {
  return state === 'queued' || state === 'running';
}

/** One analysis job, `GET /api/v1/analyses/{id}`. */
export function useAnalysis(id: string | null) {
  const { status } = useLiveStatus();
  const pollMs = status === 'live' ? ANALYSIS_LIVE_POLL_MS : ANALYSIS_POLL_MS;
  return useQuery({
    queryKey: queryKeys.analyses.detail(id ?? ''),
    queryFn: ({ signal }) => apiGet('/api/v1/analyses/{analysis_id}', { params: { analysis_id: id ?? '' }, signal }),
    enabled: id !== null && id !== '',
    staleTime: 30_000,
    refetchInterval: (query) => (isActiveAnalysis(query.state.data?.state) ? pollMs : false),
  });
}

/**
 * `POST /api/v1/incidents/{id}/analysis` with `{}` (core's default provider): 202 `{id, reused:
 * false}` or 200 `{id, reused: true}`. A 403 `writes-disabled` marks writes as disabled for the
 * session. Other refusals stay on the mutation's `error` for the view to explain
 * (views/incidents/analysisErrors.ts).
 */
export function useRequestAnalysis(incidentId: string) {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: () => apiPost('/api/v1/incidents/{incident_id}/analysis', {}, { params: { incident_id: incidentId } }),
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.incidents.detail(incidentId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.analyses.detail(created.id) });
    },
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
    },
  });
}
