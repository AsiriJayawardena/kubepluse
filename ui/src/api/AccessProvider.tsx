import { useCallback, useMemo, useState, type ReactNode } from 'react';

import { AccessContext, type AccessContextValue, type WriteAccess } from './access';

/** Session state for what the auth mode allows; see access.ts. */
export function AccessProvider({ children, initialWrites = 'unknown' }: { children: ReactNode; initialWrites?: WriteAccess }) {
  const [writes, setWrites] = useState<WriteAccess>(initialWrites);
  const markWritesDisabled = useCallback(() => setWrites('disabled'), []);
  const value = useMemo<AccessContextValue>(() => ({ writes, markWritesDisabled }), [writes, markWritesDisabled]);
  return <AccessContext.Provider value={value}>{children}</AccessContext.Provider>;
}
