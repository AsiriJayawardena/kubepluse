/** A fake live stream for tests: emit SSE events and change the connection status by hand. */
import { act } from '@testing-library/react';

import type { LiveStreamFactory } from '../sse/live';
import type { StreamHandlers, StreamStatus } from '../sse/stream';

export interface FakeStream {
  factory: LiveStreamFactory;
  /** Delivers an SSE event as the real stream would. */
  emit: (type: string, data: unknown, id?: string) => void;
  setStatus: (status: StreamStatus) => void;
  /** Simulates a successful reconnect (onReconnected). */
  reconnected: () => void;
  readonly started: boolean;
}

export function createFakeStream(initial: StreamStatus = 'live'): FakeStream {
  let handlers: StreamHandlers | null = null;
  let started = false;
  const factory: LiveStreamFactory = (h) => {
    handlers = h;
    return {
      start: () => {
        started = true;
        h.onStatus(initial);
      },
      stop: () => {
        started = false;
      },
    };
  };
  return {
    factory,
    emit: (type, data, id) => act(() => handlers?.onEvent({ type, data, id: id ?? null })),
    setStatus: (status) => act(() => handlers?.onStatus(status)),
    reconnected: () => act(() => handlers?.onReconnected?.()),
    get started() {
      return started;
    },
  };
}
