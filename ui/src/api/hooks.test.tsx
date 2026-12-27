import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import { AppProviders } from '../AppProviders';
import { installApi, problem } from '../test/api';
import { defaultRoutes, timelineFixture } from '../test/fixtures';
import { createTestQueryClient } from '../test/render';
import { aboutTokenFixture } from '../test/settingsFixtures';
import { useWriteAccess } from './access';
import { useAssessment, useCreateAssessment, useTimeline } from './hooks';
import { useAbout } from './hooks/settings';

function wrapper() {
  const queryClient = createTestQueryClient();
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <AppProviders queryClient={queryClient} streamFactory={null}>
        {children}
      </AppProviders>
    );
  };
}

describe('write access', () => {
  it('knows from core that writes are off, before anyone tries one', async () => {
    const api = installApi(defaultRoutes());
    const { result } = renderHook(() => useWriteAccess(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.writes).toBe('disabled'));
    expect(api.callsTo('GET', '/api/v1/about')).toHaveLength(1);
  });

  it('leaves writes on when core allows them, or cannot say', async () => {
    installApi({ 'GET /api/v1/about': { body: aboutTokenFixture } });
    const { result, unmount } = renderHook(() => ({ access: useWriteAccess(), about: useAbout() }), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.about.isSuccess).toBe(true));
    expect(result.current.access.writes).toBe('unknown');
    unmount();

    installApi({ 'GET /api/v1/about': problem(503, null, 'starting') });
    const failing = renderHook(() => ({ access: useWriteAccess(), about: useAbout() }), { wrapper: wrapper() });
    await waitFor(() => expect(failing.result.current.about.isError).toBe(true));
    expect(failing.result.current.access.writes).toBe('unknown');
  });
});

describe('useCreateAssessment', () => {
  it('marks writes disabled for the session on 403 writes-disabled', async () => {
    installApi({ ...defaultRoutes(), 'GET /api/v1/about': { body: aboutTokenFixture } });
    const { result } = renderHook(() => ({ create: useCreateAssessment(), access: useWriteAccess() }), {
      wrapper: wrapper(),
    });
    expect(result.current.access.writes).toBe('unknown');

    act(() => result.current.create.mutate({ target_version: '1.24', scope: 'cluster' }));

    await waitFor(() => expect(result.current.access.writes).toBe('disabled'));
    expect(result.current.create.error).toMatchObject({ status: 403, writesDisabled: true });
  });

  it('leaves writes alone on other errors', async () => {
    installApi({ 'POST /api/v1/assessments': problem(503, 'crd-not-installed', 'the CRD is missing') });
    const { result } = renderHook(() => ({ create: useCreateAssessment(), access: useWriteAccess() }), {
      wrapper: wrapper(),
    });

    act(() => result.current.create.mutate({ target_version: '1.24', scope: 'cluster' }));

    await waitFor(() => expect(result.current.create.isError).toBe(true));
    expect(result.current.access.writes).toBe('unknown');
  });
});

describe('useAssessment', () => {
  it('does not fetch without an id', () => {
    const api = installApi(defaultRoutes());
    renderHook(() => useAssessment(null), { wrapper: wrapper() });
    expect(api.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/assessments'))).toEqual([]);
  });

  it('fails fast on 404 unless the assessment was just created', async () => {
    installApi(defaultRoutes());
    const { result } = renderHook(() => useAssessment('nope'), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.failureCount).toBe(1);
  });
});

describe('useTimeline', () => {
  it('asks for the window, types and actor, and pages with the cursor', async () => {
    const api = installApi({
      'GET /api/v1/timeline': ({ query }) =>
        query.get('cursor')
          ? { body: { items: [], next_cursor: null } }
          : { body: { ...timelineFixture, next_cursor: 'c2' } },
    });
    const before = Date.now();
    const { result } = renderHook(
      () => useTimeline({ windowHours: 6, types: ['change', 'finding'], actor: 'all' }),
      { wrapper: wrapper() },
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const [first] = api.callsTo('GET', '/api/v1/timeline');
    expect(first?.searchParams.get('types')).toBe('change,finding');
    expect(first?.searchParams.get('actor')).toBe('all');
    expect(first?.searchParams.get('limit')).toBe('100');
    const from = first?.searchParams.get('from') ?? '';
    expect(from).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/);
    expect(before - Date.parse(from)).toBeGreaterThanOrEqual(6 * 3_600_000 - 1_000);
    expect(result.current.hasNextPage).toBe(true);

    await act(() => result.current.fetchNextPage());
    expect(api.callsTo('GET', '/api/v1/timeline')[1]?.searchParams.get('cursor')).toBe('c2');
    await waitFor(() => expect(result.current.hasNextPage).toBe(false));
    expect(result.current.data?.pages).toHaveLength(2);
  });
});
