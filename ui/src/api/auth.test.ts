import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { apiGet, setBearerToken } from './client';
import { authHeaders, closeSignIn, getToken, handleUnauthorized, openSignIn, signIn, signOut, useAuth } from './auth';
import { installApi, problem } from '../test/api';

afterEach(() => vi.restoreAllMocks());

const KEY = 'kubepulse.token';

function getAuthVersion(): number {
  return renderHook(() => useAuth()).result.current.version;
}

describe('token store', () => {
  it('keeps the token in memory and localStorage by default, never in sessionStorage', () => {
    expect(signIn('  tok-123  ')).toBe(true);
    expect(getToken()).toBe('tok-123');
    expect(authHeaders()).toEqual({ Authorization: 'Bearer tok-123' });
    expect(window.localStorage.getItem(KEY)).toBe('tok-123');
    expect(window.sessionStorage.length).toBe(0);
  });

  it('ignores an empty token', () => {
    expect(signIn('   ')).toBe(false);
    expect(getToken()).toBeNull();
    expect(authHeaders()).toEqual({});
  });

  it('with remember off, keeps the token in memory only and drops a stored copy', () => {
    window.localStorage.setItem(KEY, 'old');
    signIn('tok', { remember: false });
    expect(getToken()).toBe('tok');
    expect(window.localStorage.getItem(KEY)).toBeNull();
    expect(window.localStorage.length).toBe(0);
  });

  it('survives a reload: a fresh module instance reads localStorage', async () => {
    signIn('persisted');
    vi.resetModules();
    const fresh = await import('./auth');
    expect(fresh.getToken()).toBe('persisted');
    expect(fresh.authHeaders()).toEqual({ Authorization: 'Bearer persisted' });
  });

  it('does not survive a reload when remember was off', async () => {
    signIn('temp', { remember: false });
    vi.resetModules();
    const fresh = await import('./auth');
    expect(fresh.getToken()).toBeNull();
  });

  it('signs out of memory and localStorage', () => {
    signIn('tok');
    signOut();
    expect(getToken()).toBeNull();
    expect(window.localStorage.getItem(KEY)).toBeNull();
    expect(authHeaders()).toEqual({});
  });

  it('clears the stored token on 401 and asks again', () => {
    signIn('stale');
    handleUnauthorized();
    expect(getToken()).toBeNull();
    expect(window.localStorage.getItem(KEY)).toBeNull();
  });

  it('replaces the stored token when a different one is entered, and clears it if not remembered', () => {
    signIn('first');
    signIn('second');
    expect(window.localStorage.getItem(KEY)).toBe('second');
    signIn('third', { remember: false });
    expect(getToken()).toBe('third');
    expect(window.localStorage.getItem(KEY)).toBeNull();
  });

  it('removes a leftover sessionStorage copy from an earlier build', () => {
    window.sessionStorage.setItem(KEY, 'legacy');
    signIn('tok');
    expect(window.sessionStorage.getItem(KEY)).toBeNull();
  });

  it('keeps working in memory when localStorage throws', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    expect(() => signIn('tok')).not.toThrow();
    expect(getToken()).toBe('tok');
    expect(() => handleUnauthorized()).not.toThrow();
    expect(() => signOut()).not.toThrow();
    vi.resetModules();
    const fresh = await import('./auth');
    expect(fresh.getToken()).toBeNull();
  });

  it('never writes the token to the console', () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    signIn('super-secret');
    handleUnauthorized();
    signIn('super-secret');
    signOut();
    for (const spy of spies) expect(JSON.stringify(spy.mock.calls)).not.toContain('super-secret');
  });

  it('opens and closes the prompt', () => {
    openSignIn();
    closeSignIn();
    handleUnauthorized();
  });
});

describe('other tabs (storage event)', () => {
  const fire = (key: string | null, newValue: string | null) =>
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key, newValue }));
    });

  it('signs this tab out when another tab removes the stored token', () => {
    signIn('tok');
    const version = getAuthVersion();
    fire(KEY, null);
    expect(getToken()).toBeNull();
    expect(authHeaders()).toEqual({});
    expect(getAuthVersion()).toBe(version + 1);
  });

  it('takes over a different token stored by another tab', () => {
    signIn('old');
    fire(KEY, ' new ');
    expect(getToken()).toBe('new');
    expect(authHeaders()).toEqual({ Authorization: 'Bearer new' });
  });

  it('signs in a signed-out tab when another tab signs in', () => {
    fire(KEY, 'from-other-tab');
    expect(getToken()).toBe('from-other-tab');
  });

  it('is signed out when the whole storage is cleared, and ignores other keys and unchanged tokens', () => {
    signIn('tok');
    const version = getAuthVersion();
    fire('kubepulse.sideNav', 'rail');
    fire(KEY, 'tok');
    expect(getToken()).toBe('tok');
    expect(getAuthVersion()).toBe(version);
    fire(null, null);
    expect(getToken()).toBeNull();
  });
});

describe('the API client and 401', () => {
  it('sends the bearer token on every request', async () => {
    const api = installApi({ 'GET /api/v1/overview': { body: {} } });
    setBearerToken('abc');
    await apiGet('/api/v1/overview');
    const init = api.mock.calls[0]?.[1];
    expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer abc');
  });

  it('clears the token on 401 and asks again', async () => {
    installApi({ 'GET /api/v1/overview': problem(401, 'unauthorized', 'token required', 'Unauthorized') });
    signIn('expired');
    await expect(apiGet('/api/v1/overview')).rejects.toMatchObject({ status: 401 });
    expect(getToken()).toBeNull();
    expect(window.localStorage.getItem(KEY)).toBeNull();
    expect(authHeaders()).toEqual({});
  });

  it('never puts the token in the request URL', async () => {
    const api = installApi({ 'GET /api/v1/overview': { body: {} } });
    signIn('url-secret');
    await apiGet('/api/v1/overview');
    expect(String(api.mock.calls[0]?.[0])).not.toContain('url-secret');
  });
});
