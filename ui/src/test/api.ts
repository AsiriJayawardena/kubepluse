/**
 * A fetch mock that answers core's REST API from route handlers, for view and hook tests.
 * Keys are `METHOD /path/:param`. Unknown routes answer 404 problem+json, like core. The route
 * types and matching live in ./routes.ts (no Vitest there), which the dev mock server shares.
 */
import { vi } from 'vitest';

import { answer, compileRoutes, type Handler, type Reply, type Routes } from './routes';

export { problem, type ApiRequest, type Handler, type Reply, type Routes } from './routes';

/** A handler that never answers: the query stays loading. */
export const never: Handler = () => new Promise<Reply>(() => {});

function toResponse(reply: Reply): Response {
  const status = reply.status ?? 200;
  const isProblem = status >= 400;
  return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), {
    status,
    headers: { 'Content-Type': isProblem ? 'application/problem+json' : 'application/json', ...reply.headers },
  });
}

/** Installs the mock as the global fetch and returns it, so tests can inspect calls. */
export function installApi(routes: Routes) {
  let compiled = compileRoutes(routes);
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const href = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const url = new URL(href, 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined;
    return toResponse(await answer(compiled, method, url, body, new Headers(init?.headers)));
  });
  vi.stubGlobal('fetch', fetchMock);
  return Object.assign(fetchMock, {
    /** Replaces or adds routes for the rest of the test. */
    use(more: Routes) {
      compiled = [...compileRoutes(more), ...compiled];
    },
    /** Calls to `METHOD path` (path without the query). */
    callsTo(method: string, path: string): URL[] {
      return fetchMock.mock.calls
        .filter(([, init]) => (init?.method ?? 'GET').toUpperCase() === method)
        .map(([input]) => new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, 'http://localhost'))
        .filter((url) => url.pathname === path);
    },
  });
}

export type ApiMock = ReturnType<typeof installApi>;
