/**
 * Route tables for the mocked API, free of Vitest so the dev-only mock server (src/mock/) can load
 * them too. Keys are `METHOD /path/:param`; src/test/api.ts installs them as the global fetch in
 * tests, and scripts/mockApiPlugin.ts serves them from the Vite dev server in `pnpm dev:mock`.
 */

export interface ApiRequest {
  method: string;
  path: string;
  params: Record<string, string>;
  query: URLSearchParams;
  body: unknown;
  headers: Headers;
}

export interface Reply {
  status?: number;
  body?: unknown;
  /** Extra response headers, such as Retry-After. */
  headers?: Record<string, string>;
}

export type Handler = (request: ApiRequest) => Reply | Promise<Reply>;
export type Routes = Record<string, Handler | Reply>;

const PROBLEM_BASE = 'https://kubepulse.example.io/problems/';

/** An RFC 7807 reply as core sends it (core/kubepulse/api/problems.py). */
export function problem(status: number, type: string | null, detail: string, title?: string): Reply {
  return {
    status,
    body: { type: type ? `${PROBLEM_BASE}${type}` : 'about:blank', title: title ?? `HTTP ${status}`, status, detail },
  };
}

export interface CompiledRoute {
  method: string;
  regex: RegExp;
  names: string[];
  handler: Handler | Reply;
}

export function compileRoutes(routes: Routes): CompiledRoute[] {
  return Object.entries(routes).map(([key, handler]) => {
    const [method = 'GET', pattern = '/'] = key.split(' ');
    const names: string[] = [];
    const source = pattern.replace(/:([A-Za-z_]+)/g, (_, name: string) => {
      names.push(name);
      return '([^/]+)';
    });
    return { method: method.toUpperCase(), regex: new RegExp(`^${source}$`), names, handler };
  });
}

/**
 * Answers one request from compiled routes (first match wins). Unknown routes answer 404
 * problem+json, as core does.
 */
export async function answer(
  compiled: readonly CompiledRoute[],
  method: string,
  url: URL,
  body: unknown,
  headers: Headers,
): Promise<Reply> {
  for (const route of compiled) {
    if (route.method !== method) continue;
    const match = route.regex.exec(url.pathname);
    if (!match) continue;
    const params = Object.fromEntries(route.names.map((name, i) => [name, decodeURIComponent(match[i + 1] ?? '')]));
    return typeof route.handler === 'function'
      ? await route.handler({ method, path: url.pathname, params, query: url.searchParams, body, headers })
      : route.handler;
  }
  return problem(404, null, `no mock for ${method} ${url.pathname}`, 'Not Found');
}
