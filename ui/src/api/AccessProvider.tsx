import { useCallback, useMemo, useState, type ReactNode } from 'react';

import { AccessContext, type AccessContextValue, type WriteAccess } from './access';
import { useAuth } from './auth';
import { useAbout } from './hooks/settings';

/**
 * What the auth mode allows; see access.ts. Core says it up front (`writes_enabled` in
 * `GET /about`), so a write button is never offered and then refused. A 403 `writes-disabled`
 * still turns writes off, for a core that changed under an open page; signing in or out (a new auth
 * version) asks again.
 */
export function AccessProvider({ children, initialWrites = 'unknown' }: { children: ReactNode; initialWrites?: WriteAccess }) {
  const { version } = useAuth();
  const about = useAbout();
  const [disabledAt, setDisabledAt] = useState<number | null>(initialWrites === 'disabled' ? version : null);
  const writes: WriteAccess = disabledAt === version || about.data?.writes_enabled === false ? 'disabled' : 'unknown';
  const markWritesDisabled = useCallback(() => setDisabledAt(version), [version]);
  const value = useMemo<AccessContextValue>(() => ({ writes, markWritesDisabled }), [writes, markWritesDisabled]);
  return <AccessContext.Provider value={value}>{children}</AccessContext.Provider>;
}
