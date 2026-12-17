/**
 * Dashboard token (auth mode `token`; docs/specs/api.md, "Authentication and authorization").
 *
 * Decision 2026-12-16 (the user's choice; docs/specs/ui-design.md, "Sign-in"): the token lives in
 * memory and, when "Keep me signed in on this browser" is on (the default), in `localStorage`, so
 * refreshes and browser restarts stay signed in. Storage access is wrapped in try/catch (it can be
 * blocked). Risk: a script on core's origin could read it; the strict CSP, no third-party origins,
 * and clearing on sign-out, on 401 (API or SSE) and on a token switch are the mitigations. The token
 * is never logged, put in a URL or shown back to the user.
 *
 * This is a small external store, so the client, the SSE stream and React components share one
 * state without a provider. `version` changes on every sign-in and sign-out: the live stream
 * restarts on it, and write-access state resets.
 */
import { useSyncExternalStore } from 'react';

const STORAGE_KEY = 'kubepulse.token';
// An earlier build kept a per-tab copy here; it is removed whenever the token is cleared.
const LEGACY_SESSION_KEY = 'kubepulse.token';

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

function readStored(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStored(value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(STORAGE_KEY);
    else window.localStorage.setItem(STORAGE_KEY, value);
  } catch {
    // Storage blocked or full: the token stays in memory only.
  }
}

function clearLegacy(): void {
  try {
    window.sessionStorage.removeItem(LEGACY_SESSION_KEY);
  } catch {
    // Nothing to clear.
  }
}

/** Picks up a token saved earlier in this tab, once. */
function restore(): void {
  if (restored) return;
  restored = true;
  if (typeof window === 'undefined') return;
  const saved = readStored();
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

/**
 * Stores the token and closes the dialog. An empty token is ignored. `remember` (default true)
 * also writes it to localStorage; false keeps it in memory only and removes any stored copy. A
 * different token than the current one clears the old stored copy first.
 */
export function signIn(value: string, { remember = true }: { remember?: boolean } = {}): boolean {
  const trimmed = value.trim();
  if (!trimmed) return false;
  restore();
  if (token !== null && token !== trimmed) writeStored(null);
  token = trimmed;
  clearLegacy();
  writeStored(remember ? trimmed : null);
  emit({ signedIn: true, version: state.version + 1, promptOpen: false, reason: null });
  return true;
}

export function signOut(): void {
  restore();
  token = null;
  writeStored(null);
  clearLegacy();
  emit({ signedIn: false, version: state.version + 1, promptOpen: false, reason: null });
}

/** Core answered 401: the token is missing, wrong or expired. Clear it and ask again. */
export function handleUnauthorized(): void {
  restore();
  const had = token !== null;
  token = null;
  writeStored(null);
  clearLegacy();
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

/**
 * Another tab changed the stored token (the browser fires `storage` in the other tabs only).
 * Signing out there clears the token here too; a different token replaces this tab's. A tab that
 * signed in with "Keep me signed in" off holds a memory-only token and is also signed out by
 * another tab's sign-out: the intent of a sign-out is to end sessions on this browser.
 */
function onStorage(event: StorageEvent): void {
  // `key` is null when the whole storage was cleared.
  if (event.key !== null && event.key !== STORAGE_KEY) return;
  restore();
  const next = event.key === null ? null : event.newValue?.trim() || null;
  if (next === token) return;
  token = next;
  emit({ signedIn: next !== null, version: state.version + 1, promptOpen: next === null ? state.promptOpen : false, reason: next === null ? state.reason : null });
}

if (typeof window !== 'undefined') window.addEventListener('storage', onStorage);

/** Tests: back to a signed-out state. `reload` simulates a page reload: the token is read from localStorage again. */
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
