import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import { ThemeProvider } from './theme/ThemeProvider';
import type { ThemeChoice } from './theme/theme';

export interface AppProvidersProps {
  queryClient: QueryClient;
  children: ReactNode;
  initialThemeChoice?: ThemeChoice;
}

/** App-wide providers, shared by main.tsx and the tests. */
export function AppProviders({ queryClient, children, initialThemeChoice }: AppProvidersProps) {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider initialChoice={initialThemeChoice}>{children}</ThemeProvider>
    </QueryClientProvider>
  );
}
