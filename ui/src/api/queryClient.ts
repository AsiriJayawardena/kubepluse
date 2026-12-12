import { QueryClient } from '@tanstack/react-query';

/**
 * TanStack Query client. Views get data through query hooks (src/api/hooks/, Phase 2 and 4);
 * SSE events from /api/v1/stream invalidate the matching queries (src/sse/, Phase 4).
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: 1,
      },
    },
  });
}
