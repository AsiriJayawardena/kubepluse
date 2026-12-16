import { useCallback, useMemo, useState, type ReactNode } from 'react';

import { AccessContext, type AccessContextValue, type WriteAccess } from './access';
import { useAuth } from './auth';

/**
 * Session state for what the auth mode allows; see access.ts. Signing in or out changes the auth
 * version, which re-enables write controls; a 403 `writes-disabled` after that turns them off again.
 */
export function AccessProvider({ children, initialWrites = 'unknown' }: { children: ReactNode; initialWrites?: WriteAccess }) {
  const { version } = useAuth();
  const [disabledAt, setDisabledAt] = useState<number | null>(initialWrites === 'disabled' ? version : null);
  const writes: WriteAccess = disabledAt === version ? 'disabled' : 'unknown';
  const markWritesDisabled = useCallback(() => setDisabledAt(version), [version]);
  const value = useMemo<AccessContextValue>(() => ({ writes, markWritesDisabled }), [writes, markWritesDisabled]);
  return <AccessContext.Provider value={value}>{children}</AccessContext.Provider>;
}
