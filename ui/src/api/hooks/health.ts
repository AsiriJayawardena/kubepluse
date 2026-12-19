/**
 * System health: core's `/readyz` checks, polled (no SSE type covers them). Used by Settings.
 */
import { useQuery } from '@tanstack/react-query';

import { apiGet, apiGetReadiness } from '../client';
import { queryKeys } from '../queryKeys';

/** How often Settings re-reads `/readyz`; core's own metrics-store ping runs every 10 s. */
export const HEALTH_POLL_MS = 10_000;

export function useReadiness() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => apiGetReadiness(signal),
    staleTime: HEALTH_POLL_MS / 2,
    refetchInterval: HEALTH_POLL_MS,
  });
}

/**
 * The newest provider call in the audit log, for About ("the model KubePulse last used"). Core
 * exposes no provider setting, so the audit log is the only place a provider and model are named.
 */
export function useLastProviderCall() {
  return useQuery({
    queryKey: [...queryKeys.audit.all, 'last-provider-call'] as const,
    queryFn: ({ signal }) => apiGet('/api/v1/audit', { query: { type: 'provider_call', limit: 1 }, signal }),
    staleTime: 60_000,
  });
}
