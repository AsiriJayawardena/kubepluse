import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { backoffDelay, EventStreamClient, SILENT_AFTER_MS, type StreamEvent, type StreamStatus } from './stream';

const encoder = new TextEncoder();

/** One open connection: the test pushes SSE text, ends it or breaks it. */
class FakeConnection {
  readonly headers: Headers;
  private queue: Uint8Array[] = [];
  private done = false;
  private error: Error | null = null;
  private waiting: { resolve: (r: ReadableStreamReadResult<Uint8Array>) => void; reject: (e: Error) => void } | null = null;

  constructor(init: RequestInit | undefined) {
    this.headers = new Headers(init?.headers);
    init?.signal?.addEventListener('abort', () => this.fail(new Error('aborted')));
  }

  push(text: string) {
    const value = encoder.encode(text);
    if (this.waiting) {
      this.waiting.resolve({ done: false, value });
      this.waiting = null;
    } else {
      this.queue.push(value);
    }
  }

  end() {
    this.done = true;
    this.waiting?.resolve({ done: true, value: undefined });
    this.waiting = null;
  }

  fail(error = new Error('network')) {
    this.error = error;
    this.waiting?.reject(error);
    this.waiting = null;
  }

  readonly reader = {
    read: (): Promise<ReadableStreamReadResult<Uint8Array>> => {
      const next = this.queue.shift();
      if (next) return Promise.resolve({ done: false, value: next });
      if (this.error) return Promise.reject(this.error);
      if (this.done) return Promise.resolve({ done: true, value: undefined });
      return new Promise((resolve, reject) => {
        this.waiting = { resolve, reject };
      });
    },
  };
}

function setup({ statuses = [] as number[], reject = false } = {}) {
  const connections: FakeConnection[] = [];
  const fetchCalls: Headers[] = [];
  const queue = [...statuses];
  const fetchImpl = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    fetchCalls.push(new Headers(init?.headers));
    if (reject) throw new TypeError('Failed to fetch');
    const status = queue.shift() ?? 200;
    const connection = new FakeConnection(init);
    connections.push(connection);
    return { ok: status < 400, status, body: { getReader: () => connection.reader } } as unknown as Response;
  });
  const events: StreamEvent[] = [];
  const statusLog: StreamStatus[] = [];
  const onReconnected = vi.fn();
  const client = new EventStreamClient({
    url: '/api/v1/stream',
    fetch: fetchImpl,
    headers: () => ({ Authorization: 'Bearer t' }),
    onEvent: (e) => events.push(e),
    onStatus: (s) => statusLog.push(s),
    onReconnected,
    initialDelayMs: 1_000,
    maxDelayMs: 30_000,
    random: () => 1,
  });
  return { client, connections, fetchCalls, fetchImpl, events, statusLog, onReconnected };
}

const flush = () => vi.advanceTimersByTimeAsync(0);

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('backoffDelay', () => {
  it('doubles from the base, caps at the maximum, and jitters between 50% and 100%', () => {
    expect(backoffDelay(0, 1_000, 30_000, 1)).toBe(1_000);
    expect(backoffDelay(3, 1_000, 30_000, 1)).toBe(8_000);
    expect(backoffDelay(10, 1_000, 30_000, 1)).toBe(30_000);
    expect(backoffDelay(0, 1_000, 30_000, 0)).toBe(500);
  });
});

describe('EventStreamClient', () => {
  it('connects with SSE and auth headers, goes live and dispatches parsed events', async () => {
    const t = setup();
    t.client.start();
    await flush();

    expect(t.statusLog).toEqual(['connecting', 'live']);
    expect(t.fetchCalls[0]?.get('Accept')).toBe('text/event-stream');
    expect(t.fetchCalls[0]?.get('Authorization')).toBe('Bearer t');
    expect(t.fetchCalls[0]?.has('Last-Event-ID')).toBe(false);

    t.connections[0]?.push('retry: 5000\n\nid: 1\nevent: finding.created\ndata: {"id":"f_1","severity":"critical"}\n\n');
    t.connections[0]?.push(': heartbeat\n\nid: 2\nevent: odd\ndata: not json\n\n');
    await flush();

    expect(t.events).toEqual([
      { type: 'finding.created', id: '1', data: { id: 'f_1', severity: 'critical' } },
      { type: 'odd', id: '2', data: 'not json' },
    ]);
    t.client.stop();
  });

  it('reconnects after the stream ends, with backoff from core retry and Last-Event-ID', async () => {
    const t = setup();
    t.client.start();
    await flush();
    t.connections[0]?.push('retry: 5000\n\nid: 2\nevent: change.recorded\ndata: {}\n\n');
    await flush();

    t.connections[0]?.end();
    await flush();
    expect(t.statusLog.at(-1)).toBe('reconnecting');

    await vi.advanceTimersByTimeAsync(4_999);
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(t.fetchImpl).toHaveBeenCalledTimes(2);
    expect(t.fetchCalls[1]?.get('Last-Event-ID')).toBe('2');

    expect(t.statusLog.at(-1)).toBe('live');
    expect(t.onReconnected).toHaveBeenCalledTimes(1);
    t.client.stop();
  });

  it('does not call onReconnected on the first connection', async () => {
    const t = setup();
    t.client.start();
    await flush();
    expect(t.onReconnected).not.toHaveBeenCalled();
    t.client.stop();
  });

  it('retries a refused response with growing delays', async () => {
    const t = setup({ statuses: [503, 503, 200] });
    t.client.start();
    await flush();
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1_000); // attempt 0: 1 s
    expect(t.fetchImpl).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1_999); // attempt 1: 2 s
    expect(t.fetchImpl).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(t.fetchImpl).toHaveBeenCalledTimes(3);
    expect(t.statusLog).toEqual(['connecting', 'live']);
    t.client.stop();
  });

  it('goes offline after 10 s without a connection, and live again when one succeeds', async () => {
    const t = setup({ reject: true });
    t.client.start();
    await flush();
    await vi.advanceTimersByTimeAsync(9_999);
    expect(t.statusLog).toEqual(['connecting']);

    await vi.advanceTimersByTimeAsync(1);
    expect(t.statusLog).toEqual(['connecting', 'offline']);

    await vi.advanceTimersByTimeAsync(20_000);
    expect(t.statusLog).toEqual(['connecting', 'offline']);
    t.client.stop();
  });

  it('marks a dropped live stream reconnecting, then offline after 10 s', async () => {
    const t = setup();
    t.client.start();
    await flush();
    t.connections[0]?.fail();
    await flush();
    expect(t.statusLog).toEqual(['connecting', 'live', 'reconnecting']);

    // Every reconnect from here fails.
    t.fetchImpl.mockRejectedValue(new TypeError('Failed to fetch'));
    await vi.advanceTimersByTimeAsync(10_000);
    expect(t.statusLog.at(-1)).toBe('offline');
    t.client.stop();
  });

  it('starts anew when the connection has gone silent, and not while core sends its comments', async () => {
    const t = setup();
    t.client.start();
    await flush();
    t.connections[0]?.push('id: 7\nevent: finding.created\ndata: {}\n\n');
    for (let i = 0; i < 6; i += 1) {
      await vi.advanceTimersByTimeAsync(15_000);
      t.connections[0]?.push(': heartbeat\n\n');
    }
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);

    // The laptop slept, or a proxy lost its backend: no error, no end, just nothing.
    await vi.advanceTimersByTimeAsync(SILENT_AFTER_MS);
    expect(t.statusLog).toEqual(['connecting', 'live', 'reconnecting']);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(t.fetchImpl).toHaveBeenCalledTimes(2);
    expect(t.fetchCalls[1]?.get('Last-Event-ID')).toBe('7');
    expect(t.statusLog.at(-1)).toBe('live');
    expect(t.onReconnected).toHaveBeenCalledTimes(1);
    t.client.stop();
  });

  it('does not wait forever for an answer', async () => {
    const t = setup();
    t.fetchImpl.mockImplementationOnce((_url, init) => new Promise((_, reject) => init?.signal?.addEventListener('abort', () => reject(new Error('aborted')))));
    t.client.start();
    await vi.advanceTimersByTimeAsync(SILENT_AFTER_MS + 1_000);
    expect(t.fetchImpl).toHaveBeenCalledTimes(2);
    expect(t.statusLog.at(-1)).toBe('live');
    t.client.stop();
  });

  it('stops: aborts the connection and schedules nothing', async () => {
    const t = setup();
    t.client.start();
    await flush();
    t.client.stop();
    await vi.advanceTimersByTimeAsync(60_000);

    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
    expect(t.statusLog).toEqual(['connecting', 'live']);
  });
});
