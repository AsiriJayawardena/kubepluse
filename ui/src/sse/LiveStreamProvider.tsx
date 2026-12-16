import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';

import { useAuth } from '../api/auth';
import { applyInvalidations } from './invalidation';
import { defaultStreamFactory, LiveContext, type LiveState, type LiveStreamFactory } from './live';

export interface LiveStreamProviderProps {
  children: ReactNode;
  /** Stream to use; defaults to core's /api/v1/stream. `null` turns live updates off. */
  factory?: LiveStreamFactory | null;
}

/**
 * Owns the app's single SSE connection. Each event invalidates the matching queries
 * (invalidation.ts); after a reconnect every query is invalidated, in case the replay buffer
 * missed something.
 */
export function LiveStreamProvider({ children, factory = defaultStreamFactory }: LiveStreamProviderProps) {
  const queryClient = useQueryClient();
  // Signing in or out restarts the stream, so the next request carries the new token.
  const { version: authVersion } = useAuth();
  const [state, setState] = useState<LiveState>(() => ({ status: 'connecting', since: Date.now() }));

  useEffect(() => {
    if (!factory) return undefined;
    const stream = factory({
      onEvent: (event) => applyInvalidations(queryClient, event),
      onStatus: (status) => setState({ status, since: Date.now() }),
      onReconnected: () => {
        void queryClient.invalidateQueries();
      },
    });
    stream.start();
    return () => stream.stop();
  }, [factory, queryClient, authVersion]);

  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}
