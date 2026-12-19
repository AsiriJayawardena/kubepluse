import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

import { mockApi } from './scripts/mockApiPlugin.ts';

// Core serves the REST API, the SSE stream and /api/openapi.json on port 8080
// (docs/specs/api.md). In development it is core port-forwarded from kind. When 8080 is taken
// locally, port-forward elsewhere and set KUBEPULSE_CORE_URL (e.g. http://localhost:28080).
const CORE_URL = process.env.KUBEPULSE_CORE_URL || 'http://localhost:8080';

export default defineConfig(({ mode }) => {
  // `pnpm dev:mock` (mode `mock`): /api/ answers from the demo data in src/mock/ instead of a core.
  // Dev server only: the plugin has apply: 'serve' and is never added to a build.
  const mock = mode === 'mock';
  return {
    plugins: [react(), ...(mock ? [mockApi()] : [])],
    server: {
      port: 5173,
      strictPort: true,
      // Trailing slash: proxy /api/v1/... and /api/openapi.json, plus /readyz (Settings), nothing else.
      proxy: mock ? undefined : { '/api/': { target: CORE_URL }, '/readyz': { target: CORE_URL } },
    },
    preview: {
      port: 4173,
      strictPort: true,
    },
    css: {
      preprocessorOptions: {
        scss: {
          // Carbon's own Sass deprecation warnings are not actionable here.
          quietDeps: true,
        },
      },
    },
    build: {
      target: 'es2022',
      // Core serves the bundle with `font-src 'self'`, which blocks data: fonts, so fonts are never
      // inlined, whatever their size; other small assets keep Vite's default (img-src allows data:).
      assetsInlineLimit: (file: string) => (/\.(woff2?|ttf|otf)$/.test(file) ? false : undefined),
      // Carbon plus React is one large vendor chunk; the bundle budget is enforced
      // by scripts/check-dist.mjs output in CI instead of this warning.
      chunkSizeWarningLimit: 1500,
    },
    test: {
      environment: 'jsdom',
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}'],
      css: false,
      restoreMocks: true,
      // Whole-page renders with Carbon are slow when the suite runs in parallel, and the first
      // renderRoute() in each file also transforms the lazily imported views inside the test. With
      // another heavy process on the machine (core's pytest) that first test took over 15 s in
      // several files (2026-12-18 review, n5). Warming the views up in setup.ts is not an option:
      // modules imported there would bypass the test files' vi.mock calls.
      testTimeout: 30_000,
    },
  };
});
