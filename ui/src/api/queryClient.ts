import { QueryClient } from '@tanstack/react-query';

import { isApiError } from './client';

/** Client errors (4xx) won't change on retry; server and network errors get one more try. */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
  return failureCount < 1;
}

/**
 * TanStack Query client. Views get data through the hooks in src/api/hooks/; SSE events from
 * /api/v1/stream invalidate the matching queries (src/sse/).
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: shouldRetry,
      },
      mutations: {
        retry: false,
      },
    },
  });
}
