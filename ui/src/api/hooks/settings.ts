/**
 * Settings and About (docs/specs/api.md, "Settings" and "About"). `GET /settings` is the view the
 * editor is built from; `PUT /settings` stores or deletes runtime overrides. SSE `settings.changed`
 * invalidates both (src/sse/invalidation.ts), so another operator's change shows up here.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';

import { markOwnSettingsWrite } from '../../sse/ownWrites';
import { useWriteAccess } from '../access';
import { apiGet, apiPut, isApiError } from '../client';
import { queryKeys } from '../queryKeys';
import type { SettingsUpdate } from '../types';

export function useSettings() {
  return useQuery({
    queryKey: queryKeys.settings,
    queryFn: ({ signal }) => apiGet('/api/v1/settings', { signal }),
    staleTime: 30_000,
  });
}

export function useAbout() {
  return useQuery({
    queryKey: queryKeys.about,
    queryFn: ({ signal }) => apiGet('/api/v1/about', { signal }),
    staleTime: 60_000,
  });
}

/**
 * PUT /api/v1/settings. The answer is the new view, so the cache is set from it at once. A 403
 * `writes-disabled` marks writes as disabled for the session, like every other write.
 */
export function useUpdateSettings() {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: (body: SettingsUpdate) => {
      markOwnSettingsWrite();
      return apiPut('/api/v1/settings', body);
    },
    onSuccess: (view) => {
      markOwnSettingsWrite();
      queryClient.setQueryData(queryKeys.settings, view);
      void queryClient.invalidateQueries({ queryKey: queryKeys.about });
    },
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
    },
  });
}

/**
 * Core reports whether writes are allowed (`writes_enabled`), so the dashboard no longer has to
 * learn it from a refused write: when either answer says they are off, mark them off for the session.
 */
export function useCoreWriteGate(writesEnabled: boolean | undefined) {
  const { writes, markWritesDisabled } = useWriteAccess();
  useEffect(() => {
    if (writesEnabled === false && writes !== 'disabled') markWritesDisabled();
  }, [writesEnabled, writes, markWritesDisabled]);
}
