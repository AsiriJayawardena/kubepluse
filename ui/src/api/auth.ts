/**
 * Dashboard token (auth mode `token`; docs/specs/api.md, "Authentication and authorization").
 *
 * The token lives in memory. `sessionStorage` is a convenience so a reload in the same tab doesn't
 * ask again; it is wrapped in try/catch (storage can be blocked) and never `localStorage`. The token
 * is never logged, put in a URL or shown back to the user.
 *
 * This is a small external store, so the client, the SSE stream and React components share one
 * state without a provider. `version` changes on every sign-in and sign-out: the live stream
 * restarts on it, and write-access state resets.
 */
import { useSyncExternalStore } from 'react';

const STORAGE_KEY = 'kubepulse.token';

export type PromptReason = 'manual' | 'unauthorized';

export interface AuthState {
  signedIn: boolean;
  /** Bumps on every sign-in and sign-out. */
  version: number;
  /** The sign-in dialog is open. */
  promptOpen: boolean;
  /** Why it opened: the user asked, or core answered 401. */
  reason: PromptReason | null;
}

let token: string | null = null;
let restored = false;
let state: AuthState = { signedIn: false, version: 0, promptOpen: false, reason: null };
const listeners = new Set<() => void>();

function emit(next: Partial<AuthState>): void {
  state = { ...state, ...next };
  for (const listener of listeners) listener();
}

function readSession(): string | null {
  try {
    return window.sessionStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeSession(value: string | null): void {
  try {
    if (value === null) window.sessionStorage.removeItem(STORAGE_KEY);
    else window.sessionStorage.setItem(STORAGE_KEY, value);
  } catch {
    // Storage blocked or full: the token stays in memory only.
  }
}

/** Picks up a token saved earlier in this tab, once. */
function restore(): void {
  if (restored) return;
  restored = true;
  if (typeof window === 'undefined') return;
  const saved = readSession();
  if (saved && saved.trim()) {
    token = saved.trim();
    state = { ...state, signedIn: true };
  }
}

/** The bearer token, or null. */
export function getToken(): string | null {
  restore();
  return token;
}

/** `Authorization: Bearer ...` when signed in. Used by every API call and the SSE fetch. */
export function authHeaders(): Record<string, string> {
  const current = getToken();
  return current ? { Authorization: `Bearer ${current}` } : {};
}

/** Stores the token and closes the dialog. An empty token is ignored. */
export function signIn(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed) return false;
  restore();
  token = trimmed;
  writeSession(trimmed);
  emit({ signedIn: true, version: state.version + 1, promptOpen: false, reason: null });
  return true;
}

export function signOut(): void {
  restore();
  token = null;
  writeSession(null);
  emit({ signedIn: false, version: state.version + 1, promptOpen: false, reason: null });
}

/** Core answered 401: the token is missing, wrong or expired. Clear it and ask again. */
export function handleUnauthorized(): void {
  restore();
  const had = token !== null;
  token = null;
  writeSession(null);
  emit({
    signedIn: false,
    version: had ? state.version + 1 : state.version,
    promptOpen: true,
    reason: 'unauthorized',
  });
}

export function openSignIn(): void {
  restore();
  emit({ promptOpen: true, reason: state.reason ?? 'manual' });
}

export function closeSignIn(): void {
  emit({ promptOpen: false, reason: null });
}

/** Tests: back to a signed-out state. `reload` simulates a page reload: the token is read from sessionStorage again. */
export function resetAuth({ reload = false }: { reload?: boolean } = {}): void {
  token = null;
  restored = !reload;
  state = { signedIn: false, version: 0, promptOpen: false, reason: null };
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function snapshot(): AuthState {
  restore();
  return state;
}

export function useAuth(): AuthState {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}
