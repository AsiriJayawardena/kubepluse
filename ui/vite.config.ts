import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

// Core serves the REST API, the SSE stream and /api/openapi.json on port 8080
// (docs/specs/api.md). In development it is core port-forwarded from kind.
const CORE_URL = 'http://localhost:8080';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      // Trailing slash: proxy /api/v1/... and /api/openapi.json, nothing else.
      '/api/': { target: CORE_URL },
    },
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
  },
});
