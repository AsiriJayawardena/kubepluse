import { QueryClient } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';

import { AppProviders } from '../AppProviders';
import { createRoutes } from '../routes';
import type { ThemeChoice } from '../theme/theme';

export interface RenderRouteOptions {
  initialThemeChoice?: ThemeChoice;
  includeDevRoutes?: boolean;
}

/** Renders the whole app (providers, shell, routes) at `path`, in memory. */
export function renderRoute(path: string, options: RenderRouteOptions = {}) {
  const router = createMemoryRouter(createRoutes({ includeDevRoutes: options.includeDevRoutes }), {
    initialEntries: [path],
  });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const user = userEvent.setup();
  const result = render(
    <AppProviders queryClient={queryClient} initialThemeChoice={options.initialThemeChoice}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return { ...result, router, user };
}
