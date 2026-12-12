import { useState } from 'react';
// RouterProvider comes from 'react-router', not 'react-router/dom': under Vitest the two entry
// points resolve to different builds (CJS and ESM) and would not share router context. The /dom
// variant only adds flushSync support, which KubePulse does not use.
import { createBrowserRouter, RouterProvider } from 'react-router';

import { createQueryClient } from './api/queryClient';
import { AppProviders } from './AppProviders';
import { createRoutes } from './routes';

export function App() {
  const [queryClient] = useState(createQueryClient);
  const [router] = useState(() => createBrowserRouter(createRoutes()));

  return (
    <AppProviders queryClient={queryClient}>
      <RouterProvider router={router} />
    </AppProviders>
  );
}
