import { QueryClient } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';

import type { WriteAccess } from '../api/access';
import { AppProviders } from '../AppProviders';
import { createNotificationStore } from '../components/feedback/notificationStore';
import { createRoutes } from '../routes';
import type { ThemeChoice } from '../theme/theme';
import { installApi, type Routes } from './api';
import { defaultRoutes } from './fixtures';
import { aboutTokenFixture } from './settingsFixtures';
import { createFakeStream, type FakeStream } from './stream';

export interface RenderRouteOptions {
  initialThemeChoice?: ThemeChoice;
  includeDevRoutes?: boolean;
  /** Routes added to (and taking precedence over) the default fixture routes. */
  api?: Routes;
  /** A fake live stream; one is created when omitted. */
  stream?: FakeStream;
  initialWrites?: WriteAccess;
}

/** A query client for tests: no retries, so error states show at once. */
export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

/**
 * `renderRoute` against a core that accepts writes (token mode). The default fixtures are a
 * read-only core (auth mode `none`), where every write control is off.
 */
export function renderWritable(path: string, options: RenderRouteOptions = {}) {
  return renderRoute(path, { ...options, api: { 'GET /api/v1/about': { body: aboutTokenFixture }, ...options.api } });
}

/**
 * Renders the whole app (providers, shell, routes) at `path`, in memory, against the mocked API
 * (src/test/fixtures.ts) and a fake live stream.
 */
export function renderRoute(path: string, options: RenderRouteOptions = {}) {
  // The test's own routes are matched first, so they win over parameterised defaults too.
  const api = installApi(defaultRoutes());
  if (options.api) api.use(options.api);
  const stream = options.stream ?? createFakeStream();
  const router = createMemoryRouter(createRoutes({ includeDevRoutes: options.includeDevRoutes }), {
    initialEntries: [path],
  });
  const queryClient = createTestQueryClient();
  const notifications = createNotificationStore();
  const user = userEvent.setup();
  const result = render(
    <AppProviders
      queryClient={queryClient}
      initialThemeChoice={options.initialThemeChoice}
      streamFactory={stream.factory}
      initialWrites={options.initialWrites}
      notificationStore={notifications}
    >
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return { ...result, router, user, api, stream, queryClient, notifications };
}
