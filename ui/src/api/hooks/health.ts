/**
 * System health: core's `/readyz` checks, polled (no SSE type covers them). Used by Settings.
 */
import { useQuery } from '@tanstack/react-query';

import { apiGetReadiness } from '../client';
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
