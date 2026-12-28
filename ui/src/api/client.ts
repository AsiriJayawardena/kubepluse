/**
 * Typed fetch client for core's `/api/v1` (docs/specs/api.md). Every path, parameter, body and
 * response type comes from the generated src/api/schema.d.ts, so a request that doesn't match
 * the OpenAPI document fails to compile.
 *
 * Errors are RFC 7807 problem documents; they surface as ApiError. A bearer token (auth mode
 * `token`) lives in memory and, by the user's choice, in localStorage (docs/specs/ui-design.md, "Sign-in"; see auth.ts).
 */
import { authHeaders, handleUnauthorized, signIn, signOut } from './auth';
import type { paths } from './schema';
import type { Problem, Readiness } from './types';

type HttpMethod = 'get' | 'post' | 'put';

/** Paths that define `method`. */
export type PathsWith<M extends HttpMethod> = {
  [P in keyof paths]: [NonNullable<paths[P][M]>] extends [never] ? never : P;
}[keyof paths];

type Operation<P extends keyof paths, M extends HttpMethod> = NonNullable<paths[P][M]>;

type PathParams<Op> = Op extends { parameters: { path: infer T } } ? NonNullable<T> : never;
type QueryParams<Op> = Op extends { parameters: { query?: infer T } } ? NonNullable<T> : never;
// `requestBody?` is optional in the schema when the body may be omitted; a JSON body is still accepted.
type RequestBody<Op> = Op extends { requestBody?: { content: { 'application/json': infer T } } } ? NonNullable<T> : never;
type Json<R> = R extends { content: { 'application/json': infer T } } ? T : never;

/** The JSON body of the operation's success response (200, 201 or 202). */
export type SuccessBody<Op> = Op extends { responses: infer Rs }
  ? 200 extends keyof Rs
    ? Json<Rs[200]>
    : 201 extends keyof Rs
      ? Json<Rs[201]>
      : 202 extends keyof Rs
        ? Json<Rs[202]>
        : undefined
  : never;

type RequestOptions<Op> = { signal?: AbortSignal } & ([PathParams<Op>] extends [never]
  ? { params?: never }
  : { params: PathParams<Op> }) &
  ([QueryParams<Op>] extends [never] ? { query?: never } : { query?: QueryParams<Op> });

/** Options are required only when the path has parameters. */
type OptionsArg<Op> = [PathParams<Op>] extends [never] ? [options?: RequestOptions<Op>] : [options: RequestOptions<Op>];

/** Response body of GET `P`. */
export type GetResponse<P extends PathsWith<'get'>> = SuccessBody<Operation<P, 'get'>>;
/** Query parameters of GET `P`. */
export type GetQuery<P extends PathsWith<'get'>> = QueryParams<Operation<P, 'get'>>;

// ------------------------------------------------------------------ errors

/**
 * A failed request. `status` is the HTTP status, or 0 when core could not be reached at all.
 * `problem` is the RFC 7807 body when core sent one.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem | null;
  /** Retry-After in seconds, when core sent one (429, 503). */
  readonly retryAfterSeconds: number | null;
  /** Extension members of the problem document, such as `remediation_id` on a 409. */
  readonly extensions: Readonly<Record<string, unknown>>;

  constructor(
    status: number,
    problem: Problem | null,
    fallback: string,
    extra: { retryAfterSeconds?: number | null; extensions?: Record<string, unknown> } = {},
  ) {
    super(problem?.detail ?? problem?.title ?? fallback);
    this.name = 'ApiError';
    this.status = status;
    this.problem = problem;
    this.retryAfterSeconds = extra.retryAfterSeconds ?? null;
    this.extensions = extra.extensions ?? {};
  }

  /** The last segment of the problem type (`writes-disabled`, `not-found`, ...), or null. */
  get problemType(): string | null {
    const type = this.problem?.type;
    if (!type || type === 'about:blank') return null;
    return type.slice(type.lastIndexOf('/') + 1);
  }

  /** Auth mode `none`: every write answers 403 `writes-disabled` (docs/specs/api.md). */
  get writesDisabled(): boolean {
    return this.status === 403 && this.problemType === 'writes-disabled';
  }

  get notFound(): boolean {
    return this.status === 404;
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

/** A short, user-facing description of any error a query or mutation can raise. */
export function describeError(error: unknown): string {
  if (isApiError(error)) {
    if (error.status === 0) return 'KubePulse core could not be reached. Check that core is running and reachable.';
    const detail = error.problem?.detail ?? error.problem?.title ?? error.message;
    return `${error.status}: ${detail}`;
  }
  if (error instanceof Error) return error.message;
  return 'Unknown error';
}

function isProblem(value: unknown): value is Problem {
  if (typeof value !== 'object' || value === null) return false;
  const v = value as Record<string, unknown>;
  return typeof v.title === 'string' && typeof v.status === 'number';
}

// ------------------------------------------------------------------ auth

// The token store lives in auth.ts (memory plus localStorage unless the user opts out).
export { authHeaders } from './auth';

/** Auth mode `token`: sets or clears the bearer token for this tab. */
export function setBearerToken(token: string | null): void {
  if (token && token.trim()) signIn(token);
  else signOut();
}

// ------------------------------------------------------------------ requests

function buildUrl(path: string, params?: Record<string, unknown>, query?: Record<string, unknown>): string {
  const resolved = path.replace(/\{([^}]+)\}/g, (_, name: string) => {
    const value = params?.[name];
    if (value === undefined || value === null || value === '') {
      throw new Error(`Missing path parameter "${name}" for ${path}`);
    }
    return encodeURIComponent(String(value));
  });
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value === undefined || value === null) continue;
    if (Array.isArray(value)) {
      for (const item of value) search.append(key, String(item));
    } else {
      search.append(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `${resolved}?${qs}` : resolved;
}

/**
 * How long a GET may take. A connection can die without a word, and a page that waits for it forever
 * keeps its old numbers and looks as if nothing had happened. A write has no limit: it may have been done.
 */
export const GET_LIMIT_MS = 30_000;

/** The caller's signal, which also fires when the time is over. `done` ends the clock. */
function withLimit(signal: AbortSignal | undefined): { signal: AbortSignal; done: () => void } {
  const controller = new AbortController();
  const stop = () => controller.abort(signal?.reason);
  if (signal?.aborted) stop();
  else signal?.addEventListener('abort', stop, { once: true });
  const timer = setTimeout(() => controller.abort(), GET_LIMIT_MS);
  return {
    signal: controller.signal,
    done: () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', stop);
    },
  };
}

async function request<T>(method: 'GET' | 'POST' | 'PUT', url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  if (method !== 'GET') return send(method, url, body, signal, signal);
  const limit = withLimit(signal);
  try {
    return await send(method, url, body, limit.signal, signal);
  } finally {
    limit.done();
  }
}

/** `caller`: the signal of whoever asked. When that one fires, nobody waits for the answer or an error any more. */
async function send<T>(method: 'GET' | 'POST' | 'PUT', url: string, body: unknown, signal: AbortSignal | undefined, caller: AbortSignal | undefined): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...authHeaders() };
  if (body !== undefined) headers['Content-Type'] = 'application/json';

  let response: Response;
  try {
    response = await fetch(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (caller?.aborted) throw error;
    throw new ApiError(0, null, 'KubePulse core could not be reached');
  }

  if (!response.ok) {
    // The token is missing, wrong or expired: clear it and ask again (auth.ts).
    if (response.status === 401) handleUnauthorized();
    let problem: Problem | null = null;
    let extensions: Record<string, unknown> = {};
    try {
      const parsed: unknown = await response.json();
      problem = isProblem(parsed) ? parsed : null;
      if (problem) extensions = parsed as Record<string, unknown>;
    } catch {
      // Not JSON (a proxy's HTML error page, say).
    }
    const retryAfter = Number(response.headers.get('Retry-After'));
    throw new ApiError(response.status, problem, `${response.status} ${response.statusText}`.trim(), {
      retryAfterSeconds: Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
      extensions,
    });
  }
  if (response.status === 204) return undefined as T;
  try {
    return (await response.json()) as T;
  } catch (error) {
    // The time was over in the middle of the answer.
    if (signal?.aborted && !caller?.aborted) throw new ApiError(0, null, 'KubePulse core could not be reached');
    throw error;
  }
}

/** GET a typed `/api/v1` path. */
export function apiGet<P extends PathsWith<'get'>>(
  path: P,
  ...[options]: OptionsArg<Operation<P, 'get'>>
): Promise<SuccessBody<Operation<P, 'get'>>> {
  const opts = (options ?? {}) as { params?: Record<string, unknown>; query?: Record<string, unknown>; signal?: AbortSignal };
  return request('GET', buildUrl(path, opts.params, opts.query), undefined, opts.signal);
}

/** POST a typed `/api/v1` path with its JSON body. */
export function apiPost<P extends PathsWith<'post'>>(
  path: P,
  body: RequestBody<Operation<P, 'post'>>,
  ...[options]: OptionsArg<Operation<P, 'post'>>
): Promise<SuccessBody<Operation<P, 'post'>>> {
  const opts = (options ?? {}) as { params?: Record<string, unknown>; query?: Record<string, unknown>; signal?: AbortSignal };
  return request('POST', buildUrl(path, opts.params, opts.query), body, opts.signal);
}

/** PUT a typed `/api/v1` path with its JSON body (settings). */
export function apiPut<P extends PathsWith<'put'>>(
  path: P,
  body: RequestBody<Operation<P, 'put'>>,
  ...[options]: OptionsArg<Operation<P, 'put'>>
): Promise<SuccessBody<Operation<P, 'put'>>> {
  const opts = (options ?? {}) as { params?: Record<string, unknown>; query?: Record<string, unknown>; signal?: AbortSignal };
  return request('PUT', buildUrl(path, opts.params, opts.query), body, opts.signal);
}

/**
 * GET `/readyz`. Core answers 503 with the same body when it is not ready, and that body is what
 * the Settings page shows, so a 503 carrying checks is a result, not an error. Anything else (a
 * proxy's page, no answer) is an ApiError. Readiness is open to the kubelet, so no token is sent.
 */
export async function apiGetReadiness(signal?: AbortSignal): Promise<Readiness> {
  let response: Response;
  try {
    response = await fetch('/readyz', { headers: { Accept: 'application/json' }, signal });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(0, null, 'KubePulse core could not be reached');
  }
  if (response.ok || response.status === 503) {
    try {
      const parsed = (await response.json()) as Partial<Readiness> | null;
      if (parsed && typeof parsed === 'object' && typeof parsed.checks === 'object' && parsed.checks !== null) {
        return { ready: parsed.ready === true, checks: parsed.checks };
      }
    } catch {
      // Not JSON: fall through to the error below.
    }
  }
  throw new ApiError(response.status, null, `${response.status} ${response.statusText}`.trim() || 'Unexpected readiness answer');
}
