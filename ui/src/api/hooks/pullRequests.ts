/**
 * Pull-request mode (docs/specs/api.md, "Pull requests"): open a pull request for a validated
 * suggestion and follow it. Nothing here merges or applies anything. SSE `remediation.updated`
 * (which carries `pull_request_state`) invalidates every `remediations` query, this one included;
 * while the request is open the query also re-reads once a minute, as core re-reads the Git host.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useWriteAccess } from '../access';
import { apiGet, apiPost, isApiError } from '../client';
import { queryKeys } from '../queryKeys';
import type { PullRequest } from '../types';

const OPEN_POLL_MS = 60_000;

/**
 * The remediation's pull request. Enable it only when one exists (the job's `pull_request` is set):
 * a 404 means there is none and reads as null.
 */
export function usePullRequest(remediationId: string, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.remediations.pullRequest(remediationId),
    queryFn: async ({ signal }): Promise<PullRequest | null> => {
      try {
        return await apiGet('/api/v1/remediations/{remediation_id}/pull-request', {
          params: { remediation_id: remediationId },
          signal,
        });
      } catch (error) {
        if (isApiError(error) && error.notFound) return null;
        throw error;
      }
    },
    enabled,
    staleTime: 30_000,
    refetchInterval: (query) => (query.state.data?.state === 'open' || query.state.data?.state === 'creating' ? OPEN_POLL_MS : false),
  });
}

/**
 * POST .../pull-request with an empty body (core accepts none or `{}`): 201 (new) or 200 (`adopted: true`), answered when the request
 * is open or the attempt failed. A 403 `writes-disabled` marks writes off for the session; other
 * refusals stay on the mutation's `error` (views/findings/pullRequestErrors.ts).
 */
export function useOpenPullRequest(remediationId: string, findingId: string) {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: () =>
      apiPost('/api/v1/remediations/{remediation_id}/pull-request', {}, {
        params: { remediation_id: remediationId },
      }),
    onSuccess: (pullRequest) => {
      queryClient.setQueryData(queryKeys.remediations.pullRequest(remediationId), pullRequest);
      void queryClient.invalidateQueries({ queryKey: queryKeys.findings.detail(findingId) });
    },
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
      // `pull-request-exists` and `-in-progress` mean the job has a request the list does not show yet.
      void queryClient.invalidateQueries({ queryKey: queryKeys.findings.detail(findingId) });
    },
  });
}
