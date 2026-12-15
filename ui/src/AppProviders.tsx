import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import type { WriteAccess } from './api/access';
import { AccessProvider } from './api/AccessProvider';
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
}

/** App-wide providers, shared by main.tsx and the tests. */
export function AppProviders({ queryClient, children, initialThemeChoice, streamFactory, initialWrites }: AppProvidersProps) {
  return (
    <QueryClientProvider client={queryClient}>
      <LiveStreamProvider factory={streamFactory}>
        <AccessProvider initialWrites={initialWrites}>
          <ThemeProvider initialChoice={initialThemeChoice}>{children}</ThemeProvider>
        </AccessProvider>
      </LiveStreamProvider>
    </QueryClientProvider>
  );
}
