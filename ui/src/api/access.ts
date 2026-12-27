import { createContext, useContext } from 'react';

/**
 * What the auth mode allows (docs/specs/api.md, "Authentication and authorization").
 *
 * `disabled`: core says writes are off (`GET /about`, `writes_enabled: false`: auth mode `none`), or
 * it refused one with a 403 `writes-disabled`. `unknown`: core has not said so, either because it
 * allows writes or because it has not answered yet.
 */
export type WriteAccess = 'unknown' | 'disabled';

export interface AccessContextValue {
  writes: WriteAccess;
  markWritesDisabled: () => void;
}

export const AccessContext = createContext<AccessContextValue>({
  writes: 'unknown',
  markWritesDisabled: () => {},
});

export function useWriteAccess(): AccessContextValue {
  return useContext(AccessContext);
}
