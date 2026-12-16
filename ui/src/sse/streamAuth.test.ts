import { afterEach, describe, expect, it, vi } from 'vitest';

import { signIn } from '../api/auth';
import { defaultStreamFactory } from './live';

afterEach(() => vi.useRealTimers());

function sseResponse(): Response {
  return new Response(new ReadableStream({ start() {} }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

describe('the SSE fetch and the dashboard token', () => {
  it('sends Authorization: Bearer on the stream request', async () => {
    const fetchMock = vi.fn(async () => sseResponse());
    vi.stubGlobal('fetch', fetchMock);
    signIn('stream-token');

    const stream = defaultStreamFactory({ onEvent: () => {}, onStatus: () => {} });
    stream.start();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    stream.stop();

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/v1/stream');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer stream-token');
  });

  it('sends no Authorization header when signed out', async () => {
    const fetchMock = vi.fn(async () => sseResponse());
    vi.stubGlobal('fetch', fetchMock);
    const stream = defaultStreamFactory({ onEvent: () => {}, onStatus: () => {} });
    stream.start();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    stream.stop();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(new Headers(init.headers).has('Authorization')).toBe(false);
  });

  it('reports 401 so the dashboard asks for the token again', async () => {
    const fetchMock = vi.fn(async () => new Response('', { status: 401 }));
    vi.stubGlobal('fetch', fetchMock);
    signIn('old');
    const stream = defaultStreamFactory({ onEvent: () => {}, onStatus: () => {} });
    stream.start();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    stream.stop();
    const { getToken } = await import('../api/auth');
    await vi.waitFor(() => expect(getToken()).toBeNull());
    expect(window.localStorage.getItem('kubepulse.token')).toBeNull();
  });
});
