import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import type { WriteAccess } from './api/access';
import { AccessProvider } from './api/AccessProvider';
import { NotificationProvider } from './components/feedback/NotificationProvider';
import type { NotificationStore } from './components/feedback/notificationStore';
import type { LiveStreamFactory } from './sse/live';
import { LiveStreamProvider } from './sse/LiveStreamProvider';
import { ThemeProvider } from './theme/ThemeProvider';
import type { ThemeChoice } from './theme/theme';

export interface AppProvidersProps {
  queryClient: QueryClient;
  children: ReactNode;
  initialThemeChoice?: ThemeChoice;
  /** Live-update stream; defaults to core's /api/v1/stream. Tests pass a fake, or null for none. */
  streamFactory?: LiveStreamFactory | null;
  initialWrites?: WriteAccess;
  /** The notify() store; one is created when omitted. Tests pass their own to read the history. */
  notificationStore?: NotificationStore;
}

/** App-wide providers, shared by main.tsx and the tests. */
export function AppProviders({
  queryClient,
  children,
  initialThemeChoice,
  streamFactory,
  initialWrites,
  notificationStore,
}: AppProvidersProps) {
  return (
    <QueryClientProvider client={queryClient}>
      {/* Outside the live stream: SSE events raise notifications (src/sse/rules.ts). */}
      <NotificationProvider store={notificationStore}>
        <LiveStreamProvider factory={streamFactory}>
          <AccessProvider initialWrites={initialWrites}>
            <ThemeProvider initialChoice={initialThemeChoice}>{children}</ThemeProvider>
          </AccessProvider>
        </LiveStreamProvider>
      </NotificationProvider>
    </QueryClientProvider>
  );
}
