import { createContext, useContext } from 'react';

/**
 * What the auth mode allows (docs/specs/api.md, "Authentication and authorization").
 *
 * Core doesn't report its auth mode yet, so the dashboard learns it from the first refused write:
 * a 403 `writes-disabled` means `dashboard.auth.mode` is `none`, and write controls are disabled for
 * the rest of the session. `unknown` means no write has been refused so far.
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
