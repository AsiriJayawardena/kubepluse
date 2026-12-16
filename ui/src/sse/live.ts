import { createContext, useContext } from 'react';

import { authHeaders, handleUnauthorized } from '../api/auth';
import { EventStreamClient, STREAM_URL, type StreamHandlers, type StreamStatus } from './stream';

/** Something that can be started and stopped: the real stream, or a fake in tests. */
export interface LiveStream {
  start: () => void;
  stop: () => void;
}

export type LiveStreamFactory = (handlers: StreamHandlers) => LiveStream;

/** The real stream: core's `/api/v1/stream`, authenticated like every other request. */
export const defaultStreamFactory: LiveStreamFactory = (handlers) =>
  new EventStreamClient({ url: STREAM_URL, headers: authHeaders, onUnauthorized: handleUnauthorized, ...handlers });

export interface LiveState {
  status: StreamStatus;
  /** When `status` last changed (ms since the epoch). */
  since: number;
}

export const LiveContext = createContext<LiveState>({ status: 'connecting', since: 0 });

/** The live-update connection's state, for LiveIndicator and stale-data notices. */
export function useLiveStatus(): LiveState {
  return useContext(LiveContext);
}
