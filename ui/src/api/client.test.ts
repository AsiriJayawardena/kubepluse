import { afterEach, describe, expect, it, vi } from 'vitest';

import { installApi, problem } from '../test/api';
import { assessmentFixture, overviewFixture } from '../test/fixtures';
import { apiGet, apiPost, ApiError, authHeaders, describeError, GET_LIMIT_MS, isApiError, setBearerToken } from './client';
import { shouldRetry } from './queryClient';

afterEach(() => setBearerToken(null));

describe('apiGet', () => {
  it('fetches a typed path and returns its JSON', async () => {
    const api = installApi({ 'GET /api/v1/overview': { body: overviewFixture } });

    const overview = await apiGet('/api/v1/overview');

    expect(overview.cluster.version).toBe('v1.23.17');
    expect(api).toHaveBeenCalledWith('/api/v1/overview', expect.objectContaining({ method: 'GET' }));
  });

  it('encodes path parameters and serializes the query, skipping null and repeating arrays', async () => {
    const api = installApi({ 'GET /api/v1/findings': { body: { items: [], next_cursor: null } } });

    await apiGet('/api/v1/findings', {
      query: { severity: ['critical', 'high'], namespace: null, kind: 'BGPPeer', limit: 50 },
    });
    await apiGet('/api/v1/nodes/{name}', { params: { name: 'a b/c' } }).catch(() => undefined);

    const [first] = api.mock.calls[0] ?? [];
    expect(first).toBe('/api/v1/findings?severity=critical&severity=high&kind=BGPPeer&limit=50');
    expect(api.mock.calls[1]?.[0]).toBe('/api/v1/nodes/a%20b%2Fc');
  });

  it('turns a problem+json answer into an ApiError with its type', async () => {
    installApi({ 'GET /api/v1/findings/:id': problem(404, 'not-found', 'finding not found', 'Not Found') });

    const error = await apiGet('/api/v1/findings/{finding_id}', { params: { finding_id: 'f_x' } }).catch((e: unknown) => e);

    expect(isApiError(error)).toBe(true);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(404);
    expect(apiError.notFound).toBe(true);
    expect(apiError.problemType).toBe('not-found');
    expect(apiError.message).toBe('finding not found');
    expect(describeError(apiError)).toBe('404: finding not found');
  });

  it('reports an unreachable core as status 0', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));

    const error = (await apiGet('/api/v1/overview').catch((e: unknown) => e)) as ApiError;

    expect(error.status).toBe(0);
    expect(describeError(error)).toMatch(/could not be reached/);
  });

  describe('with a connection that died without a word', () => {
    const hanging = () => vi.fn((_url: RequestInfo | URL, init?: RequestInit) => new Promise<Response>((_, reject) => init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))));
    afterEach(() => vi.useRealTimers());

    it('gives up after a while, so that the page can say so', async () => {
      vi.useFakeTimers();
      vi.stubGlobal('fetch', hanging());
      let error: unknown = null;
      void apiGet('/api/v1/overview').catch((e: unknown) => (error = e));
      await vi.advanceTimersByTimeAsync(GET_LIMIT_MS - 1);
      expect(error).toBeNull();
      await vi.advanceTimersByTimeAsync(1);
      expect(describeError(error)).toMatch(/could not be reached/);
    });

    it('stops at once when the page does not need the answer any more, and leaves no clock behind', async () => {
      vi.useFakeTimers();
      vi.stubGlobal('fetch', hanging());
      const page = new AbortController();
      const asked = apiGet('/api/v1/overview', { signal: page.signal }).catch((e: unknown) => e);
      page.abort();
      expect(await asked).toMatchObject({ name: 'AbortError' });
      expect(vi.getTimerCount()).toBe(0);
    });

    it('waits for a write as long as it takes: it may have been done', async () => {
      vi.useFakeTimers();
      vi.stubGlobal('fetch', hanging());
      const done = vi.fn();
      void apiPost('/api/v1/assessments', { target_version: '1.34', scope: 'cluster' }).then(done, done);
      await vi.advanceTimersByTimeAsync(10 * GET_LIMIT_MS);
      expect(done).not.toHaveBeenCalled();
    });
  });

  it('sends the bearer token, and only when set', async () => {
    const api = installApi({ 'GET /api/v1/overview': { body: overviewFixture } });

    await apiGet('/api/v1/overview');
    setBearerToken('  s3cret  ');
    await apiGet('/api/v1/overview');

    const headers = api.mock.calls.map(([, init]) => new Headers(init?.headers));
    expect(headers[0]?.has('Authorization')).toBe(false);
    expect(headers[1]?.get('Authorization')).toBe('Bearer s3cret');
    expect(authHeaders()).toEqual({ Authorization: 'Bearer s3cret' });
  });
});

describe('apiPost', () => {
  it('posts a JSON body and returns the 202 body', async () => {
    const api = installApi({ 'POST /api/v1/assessments': { status: 202, body: { id: 'ua-1-24-abcd' } } });

    const created = await apiPost('/api/v1/assessments', { target_version: '1.24', scope: 'cluster' });

    expect(created.id).toBe('ua-1-24-abcd');
    const init = api.mock.calls[0]?.[1];
    expect(new Headers(init?.headers).get('Content-Type')).toBe('application/json');
    expect(JSON.parse(String(init?.body))).toEqual({ target_version: '1.24', scope: 'cluster' });
  });

  it('flags 403 writes-disabled (auth mode none)', async () => {
    installApi({
      'POST /api/v1/assessments': problem(403, 'writes-disabled', 'writes are disabled when dashboard.auth.mode is none', 'Forbidden'),
    });

    const error = (await apiPost('/api/v1/assessments', { target_version: '1.24', scope: 'cluster' }).catch(
      (e: unknown) => e,
    )) as ApiError;

    expect(error.writesDisabled).toBe(true);
    expect(new ApiError(403, null, 'Forbidden').writesDisabled).toBe(false);
  });
});

describe('shouldRetry', () => {
  it('retries server and network errors once, never client errors', () => {
    expect(shouldRetry(0, new ApiError(503, null, 'down'))).toBe(true);
    expect(shouldRetry(1, new ApiError(503, null, 'down'))).toBe(false);
    expect(shouldRetry(0, new ApiError(0, null, 'unreachable'))).toBe(true);
    expect(shouldRetry(0, new ApiError(404, null, 'missing'))).toBe(false);
    expect(shouldRetry(0, new ApiError(401, null, 'token'))).toBe(false);
  });

  it('keeps the fixture types honest', () => {
    expect(assessmentFixture.phase).toBe('Completed');
  });
});
