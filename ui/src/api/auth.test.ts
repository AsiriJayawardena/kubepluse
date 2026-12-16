import { afterEach, describe, expect, it, vi } from 'vitest';

import { apiGet, setBearerToken } from './client';
import { authHeaders, closeSignIn, getToken, handleUnauthorized, openSignIn, resetAuth, signIn, signOut } from './auth';
import { installApi, problem } from '../test/api';

afterEach(() => vi.restoreAllMocks());

describe('token store', () => {
  it('keeps the token in memory, and in sessionStorage but never localStorage', () => {
    expect(signIn('  tok-123  ')).toBe(true);
    expect(getToken()).toBe('tok-123');
    expect(authHeaders()).toEqual({ Authorization: 'Bearer tok-123' });
    expect(window.sessionStorage.getItem('kubepulse.token')).toBe('tok-123');
    expect(window.localStorage.length).toBe(0);
  });

  it('ignores an empty token', () => {
    expect(signIn('   ')).toBe(false);
    expect(getToken()).toBeNull();
    expect(authHeaders()).toEqual({});
  });

  it('signs out of memory and sessionStorage', () => {
    signIn('tok');
    signOut();
    expect(getToken()).toBeNull();
    expect(window.sessionStorage.getItem('kubepulse.token')).toBeNull();
    expect(authHeaders()).toEqual({});
  });

  it('picks the token up again after a reload in the same tab', () => {
    window.sessionStorage.setItem('kubepulse.token', 'saved');
    resetAuth({ reload: true });
    expect(getToken()).toBe('saved');
  });

  it('keeps working in memory when sessionStorage throws', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    expect(() => signIn('tok')).not.toThrow();
    expect(getToken()).toBe('tok');
    resetAuth({ reload: true });
    expect(getToken()).toBeNull();
  });

  it('never writes the token to the console', () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    signIn('super-secret');
    handleUnauthorized();
    signOut();
    for (const spy of spies) expect(JSON.stringify(spy.mock.calls)).not.toContain('super-secret');
  });

  it('opens and closes the prompt', () => {
    openSignIn();
    closeSignIn();
    handleUnauthorized();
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
    expect(window.sessionStorage.getItem('kubepulse.token')).toBeNull();
    expect(authHeaders()).toEqual({});
  });
});
