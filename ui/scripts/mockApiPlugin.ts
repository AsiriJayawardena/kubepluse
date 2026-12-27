/**
 * Vite plugin for `pnpm dev:mock` (vite --mode mock) and `pnpm preview:mock` (the built bundle, with
 * the same data): serves core's API from the demo data in src/mock/ instead of proxying to a running
 * core, so the dashboard can be developed, screenshotted and measured without a cluster or a
 * dashboard token.
 *
 * - `apply: 'serve'`: never part of `vite build`. vite.config.ts adds it only in mode `mock`.
 * - The demo data is loaded through a dev server (ssrLoadModule), so it is never bundled.
 * - `/readyz` answers too (Settings reads core's readiness checks).
 * - `/api/v1/stream` answers an SSE stream that only sends keep-alive comments: the live
 *   indicator shows Live, and no events are made up.
 */
import type { IncomingMessage, ServerResponse } from 'node:http';
import type { Connect, Logger, Plugin } from 'vite';

interface MockModule {
  handle: (
    method: string,
    href: string,
    bodyText: string,
    headers: Record<string, string>,
  ) => Promise<{ status: number; headers: Record<string, string>; body: string | null }>;
}

const KEEP_ALIVE_MS = 15_000;

function readBody(req: IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    req.on('data', (chunk: Buffer) => chunks.push(chunk));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

function stringHeaders(req: IncomingMessage): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(req.headers)) {
    if (typeof value === 'string') out[key] = value;
    else if (Array.isArray(value)) out[key] = value.join(', ');
  }
  return out;
}

function stream(req: IncomingMessage, res: ServerResponse): void {
  res.writeHead(200, {
    'Content-Type': 'text/event-stream',
    'Cache-Control': 'no-cache',
    Connection: 'keep-alive',
  });
  // Core sends retry: 5000 (docs/specs/api.md); the client uses it as its backoff base.
  res.write('retry: 5000\n\n');
  const timer = setInterval(() => res.write(': keep-alive\n\n'), KEEP_ALIVE_MS);
  req.on('close', () => clearInterval(timer));
}

function answerFrom(load: () => Promise<Record<string, unknown>>, logger: Logger): Connect.NextHandleFunction {
  logger.info('  KubePulse mock API: /api/ answers from src/mock/demoData.ts');
  return (req, res, next) => {
    const href = req.url ?? '';
    if (!href.startsWith('/api/') && !href.startsWith('/readyz')) {
      next();
      return;
    }
    if (href.startsWith('/api/v1/stream')) {
      stream(req, res);
      return;
    }
    void (async () => {
      try {
        const mod = (await load()) as unknown as MockModule;
        const reply = await mod.handle(req.method ?? 'GET', href, await readBody(req), stringHeaders(req));
        res.writeHead(reply.status, reply.headers);
        res.end(reply.body ?? undefined);
      } catch (error) {
        logger.error(`mock API: ${String(error)}`);
        res.writeHead(500, { 'Content-Type': 'application/problem+json' });
        res.end(JSON.stringify({ type: 'about:blank', title: 'Mock error', status: 500, detail: String(error) }));
      }
    })();
  };
}

const MOCK_SERVER = '/src/mock/server.ts';

export function mockApi(): Plugin {
  return {
    name: 'kubepulse-mock-api',
    apply: 'serve',
    configureServer(server) {
      // Vite also starts a middleware-mode server for the preview below; it only loads modules.
      if (server.config.server.middlewareMode) return;
      server.middlewares.use(answerFrom(() => server.ssrLoadModule(MOCK_SERVER), server.config.logger));
    },
    async configurePreviewServer(preview) {
      const { createServer } = await import('vite');
      const loader = await createServer({ mode: 'mock', server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
      preview.middlewares.use(answerFrom(() => loader.ssrLoadModule(MOCK_SERVER), preview.config.logger));
      preview.httpServer.on('close', () => void loader.close());
    },
  };
}
