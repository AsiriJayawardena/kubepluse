/**
 * The app's one connection to core's SSE stream (`GET /api/v1/stream`, docs/specs/api.md).
 *
 * It reads the stream with fetch rather than the browser's EventSource, because EventSource can't
 * send headers: after a manual reconnect it can't send `Last-Event-ID`, so core couldn't replay
 * what was missed, and in auth mode `token` it can't send `Authorization`. The parser follows the
 * EventSource rules (parser.ts).
 *
 * - Reconnects with exponential backoff and jitter. The base delay is core's `retry:` field
 *   (5 s today), or `initialDelayMs` until core sends one; the delay is capped at `maxDelayMs`.
 * - Sends `Last-Event-ID` on every reconnect; core replays up to 10 minutes of events.
 * - Status: `connecting` (first attempt), `live`, `reconnecting`, and `offline` once the stream has
 *   been down for `offlineAfterMs` (10 s, docs/specs/ui-design.md "What raises what").
 * - Core sends a comment every 15 s. When nothing at all comes for `silentAfterMs`, the way to core has
 *   gone without a word (a laptop that slept, a proxy that lost its backend), and the client starts anew.
 * - `onReconnected` fires after each successful reconnect (not the first connect), so callers can
 *   refetch whatever the replay buffer may not cover.
 */
import { SseParser, type SseMessage } from './parser';

export type StreamStatus = 'connecting' | 'live' | 'reconnecting' | 'offline';

export interface StreamEvent {
  type: string;
  id: string | null;
  /** The parsed JSON payload, or the raw text when it isn't JSON. Untrusted: narrow before use. */
  data: unknown;
}

export interface StreamHandlers {
  onEvent: (event: StreamEvent) => void;
  onStatus: (status: StreamStatus) => void;
  onReconnected?: () => void;
}

export interface EventStreamOptions extends StreamHandlers {
  url: string;
  fetch?: typeof fetch;
  /** Called when core answers 401: the token is missing or expired. The stream keeps retrying. */
  onUnauthorized?: () => void;
  /** Extra request headers, read on every attempt (auth). */
  headers?: () => Record<string, string>;
  initialDelayMs?: number;
  maxDelayMs?: number;
  offlineAfterMs?: number;
  silentAfterMs?: number;
  /** Jitter source in [0, 1); injectable for tests. */
  random?: () => number;
}

export const STREAM_URL = '/api/v1/stream';
export const OFFLINE_AFTER_MS = 10_000;
/** Two of core's comments may be lost, or late. */
export const SILENT_AFTER_MS = 40_000;

/** Backoff delay for the given attempt (0-based): base × 2^attempt, capped, with 50–100% jitter. */
export function backoffDelay(attempt: number, baseMs: number, maxMs: number, random: number): number {
  const ceiling = Math.min(maxMs, baseMs * 2 ** attempt);
  return Math.round(ceiling * (0.5 + 0.5 * random));
}

export class EventStreamClient {
  private readonly options: EventStreamOptions;
  private controller: AbortController | null = null;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private offlineTimer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private baseDelayMs: number;
  private lastEventId = '';
  private status: StreamStatus | null = null;
  private connectedOnce = false;
  private running = false;

  constructor(options: EventStreamOptions) {
    this.options = options;
    this.baseDelayMs = options.initialDelayMs ?? 1_000;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    this.setStatus('connecting');
    this.armOfflineTimer();
    void this.connect();
  }

  stop(): void {
    this.running = false;
    this.controller?.abort();
    this.controller = null;
    this.clearTimer('retryTimer');
    this.clearTimer('offlineTimer');
  }

  /** The id core replays after, sent as `Last-Event-ID`. */
  get lastId(): string {
    return this.lastEventId;
  }

  private async connect(): Promise<void> {
    if (!this.running) return;
    const controller = new AbortController();
    this.controller = controller;
    const fetchImpl = this.options.fetch ?? fetch;
    let silent = false;
    let silence: ReturnType<typeof setTimeout> | undefined;
    const heard = () => {
      clearTimeout(silence);
      silence = setTimeout(() => {
        silent = true;
        controller.abort();
      }, this.options.silentAfterMs ?? SILENT_AFTER_MS);
    };

    try {
      heard();
      const headers: Record<string, string> = {
        Accept: 'text/event-stream',
        ...(this.options.headers?.() ?? {}),
      };
      if (this.lastEventId) headers['Last-Event-ID'] = this.lastEventId;

      const response = await fetchImpl(this.options.url, { headers, signal: controller.signal, cache: 'no-store' });
      if (response.status === 401) this.options.onUnauthorized?.();
      if (!response.ok || !response.body) throw new Error(`stream answered ${response.status}`);

      this.opened();
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      const parser = new SseParser({
        onMessage: (message) => this.dispatch(message),
        onRetry: (ms) => {
          this.baseDelayMs = ms;
        },
      });
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        heard();
        parser.push(decoder.decode(value, { stream: true }));
      }
    } catch {
      // Network error, refused response, silence or abort: handled below.
    } finally {
      clearTimeout(silence);
    }

    if (!this.running || (controller.signal.aborted && !silent)) return;
    this.scheduleReconnect();
  }

  private opened(): void {
    const reconnect = this.connectedOnce;
    this.connectedOnce = true;
    this.attempt = 0;
    this.clearTimer('offlineTimer');
    this.setStatus('live');
    if (reconnect) this.options.onReconnected?.();
  }

  private dispatch(message: SseMessage): void {
    this.lastEventId = message.id;
    let data: unknown = message.data;
    try {
      data = JSON.parse(message.data);
    } catch {
      // Not JSON: keep the text.
    }
    this.options.onEvent({ type: message.event, id: message.id || null, data });
  }

  private scheduleReconnect(): void {
    if (this.status !== 'offline') this.setStatus(this.connectedOnce ? 'reconnecting' : 'connecting');
    this.armOfflineTimer();
    const delay = backoffDelay(
      this.attempt,
      this.baseDelayMs,
      this.options.maxDelayMs ?? 30_000,
      (this.options.random ?? Math.random)(),
    );
    this.attempt += 1;
    this.clearTimer('retryTimer');
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      void this.connect();
    }, delay);
  }

  private armOfflineTimer(): void {
    if (this.offlineTimer !== null || this.status === 'offline') return;
    this.offlineTimer = setTimeout(() => {
      this.offlineTimer = null;
      if (this.running && this.status !== 'live') this.setStatus('offline');
    }, this.options.offlineAfterMs ?? OFFLINE_AFTER_MS);
  }

  private clearTimer(name: 'retryTimer' | 'offlineTimer'): void {
    const timer = this[name];
    if (timer !== null) clearTimeout(timer);
    this[name] = null;
  }

  private setStatus(status: StreamStatus): void {
    if (status === this.status) return;
    this.status = status;
    this.options.onStatus(status);
  }
}
