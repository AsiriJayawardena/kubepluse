/**
 * A fetch mock that answers core's REST API from route handlers, for view and hook tests.
 * Keys are `METHOD /path/:param`. Unknown routes answer 404 problem+json, like core.
 */
import { vi } from 'vitest';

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

interface CompiledRoute {
  method: string;
  regex: RegExp;
  names: string[];
  handler: Handler | Reply;
}

function compile(routes: Routes): CompiledRoute[] {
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

/** Installs the mock as the global fetch and returns it, so tests can inspect calls. */
export function installApi(routes: Routes) {
  let compiled = compile(routes);
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const href = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const url = new URL(href, 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    for (const route of compiled) {
      if (route.method !== method) continue;
      const match = route.regex.exec(url.pathname);
      if (!match) continue;
      const params = Object.fromEntries(route.names.map((name, i) => [name, decodeURIComponent(match[i + 1] ?? '')]));
      const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined;
      const reply =
        typeof route.handler === 'function'
          ? await route.handler({ method, path: url.pathname, params, query: url.searchParams, body, headers: new Headers(init?.headers) })
          : route.handler;
      return toResponse(reply);
    }
    return toResponse(problem(404, null, `no mock for ${method} ${url.pathname}`, 'Not Found'));
  });
  vi.stubGlobal('fetch', fetchMock);
  return Object.assign(fetchMock, {
    /** Replaces or adds routes for the rest of the test. */
    use(more: Routes) {
      compiled = [...compile(more), ...compiled];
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
