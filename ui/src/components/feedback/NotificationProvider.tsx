import { useState, type ReactNode } from 'react';

import { NotificationContext } from './notificationContext';
import { createNotificationStore, type NotificationStore } from './notificationStore';

/** Owns the app's notify() store. The live stream raises notifications into it (src/sse/rules.ts). */
export function NotificationProvider({ children, store }: { children: ReactNode; store?: NotificationStore }) {
  const [value] = useState(() => store ?? createNotificationStore());
  return <NotificationContext.Provider value={value}>{children}</NotificationContext.Provider>;
}
