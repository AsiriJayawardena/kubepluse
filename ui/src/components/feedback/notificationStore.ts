/**
 * The notify() store (dashboard-ui skill, "Notification wrappers"). One store per app feeds the toast
 * region now and the notification panel later (Phase 4): `history` is this session's notifications,
 * newest first; `toasts` are the ones raised as toasts that have not been dismissed.
 *
 * Timing (docs/specs/ui-design.md, "Toasts"): info and success toasts dismiss themselves after 6 s,
 * pausing on hover and focus (ToastRegion runs the timers); warnings and errors stay until
 * dismissed. At most 3 are visible; the rest wait their turn.
 */
import type { FeedbackKind } from './kinds';

export interface NotifyInput {
  kind: FeedbackKind;
  /** Title, in $text-primary. */
  title: string;
  /** Body, in $text-secondary. */
  body?: string;
  /** The page the notification is about. */
  link?: { to: string; label: string };
  /** `toast`: a toast plus the panel's history. `panel`: the history only. */
  surface: 'toast' | 'panel';
  /**
   * No toast while the user is on this path: that page shows a banner for the same condition
   * (a paused rollout on its own monitor page). The notification still goes to the history.
   */
  quietOn?: string;
}

export interface AppNotification extends NotifyInput {
  id: string;
  /** ms since the epoch. */
  createdAt: number;
}

export interface NotificationState {
  /** This session's notifications, newest first, at most HISTORY_LIMIT. */
  history: readonly AppNotification[];
  /** Toasts not yet dismissed, oldest first. ToastRegion shows the first MAX_VISIBLE_TOASTS. */
  toasts: readonly AppNotification[];
}

export const MAX_VISIBLE_TOASTS = 3;
export const TOAST_TIMEOUT_MS = 6_000;
const HISTORY_LIMIT = 100;

/** Info and success go away on their own; warnings and errors stay until dismissed. */
export function autoDismisses(kind: FeedbackKind): boolean {
  return kind === 'info' || kind === 'success';
}

export interface NotificationStore {
  /** Records a notification and, for `surface: 'toast'`, raises a toast. Returns its id. */
  notify(input: NotifyInput): string;
  /** Removes a toast (it stays in the history). */
  dismiss(id: string): void;
  /** The path the user is on (ToastRegion keeps it current), for `quietOn`. */
  setPath(path: string): void;
  subscribe(listener: () => void): () => void;
  getState(): NotificationState;
}

export function createNotificationStore(now: () => number = Date.now): NotificationStore {
  let state: NotificationState = { history: [], toasts: [] };
  let path = '';
  let next = 1;
  const listeners = new Set<() => void>();
  const emit = () => {
    for (const listener of listeners) listener();
  };

  return {
    notify(input) {
      const item: AppNotification = { ...input, id: `n${next++}`, createdAt: now() };
      const toast = input.surface === 'toast' && !(input.quietOn !== undefined && input.quietOn === path);
      state = {
        history: [item, ...state.history].slice(0, HISTORY_LIMIT),
        toasts: toast ? [...state.toasts, item] : state.toasts,
      };
      emit();
      return item.id;
    },
    dismiss(id) {
      if (!state.toasts.some((t) => t.id === id)) return;
      state = { ...state, toasts: state.toasts.filter((t) => t.id !== id) };
      emit();
    },
    setPath(value) {
      path = value;
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getState: () => state,
  };
}
