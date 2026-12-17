import { createContext, useCallback, useContext, useSyncExternalStore } from 'react';

import type { NotificationState, NotificationStore, NotifyInput } from './notificationStore';

/** The app's notification store (NotificationProvider). Null outside the provider. */
export const NotificationContext = createContext<NotificationStore | null>(null);

export function useNotificationStore(): NotificationStore | null {
  return useContext(NotificationContext);
}

const EMPTY: NotificationState = { history: [], toasts: [] };
const noop = () => () => {};

/** The store's state, re-rendering on change. Empty outside the provider. */
export function useNotificationState(): NotificationState {
  const store = useNotificationStore();
  return useSyncExternalStore(store ? store.subscribe : noop, store ? store.getState : () => EMPTY);
}

/** `notify({kind, title, body, link, surface})`; does nothing outside the provider. */
export function useNotify(): (input: NotifyInput) => void {
  const store = useNotificationStore();
  return useCallback((input: NotifyInput) => void store?.notify(input), [store]);
}
