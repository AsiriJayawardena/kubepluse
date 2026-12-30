/**
 * TanStack Query hooks over the typed client. Views get data only through these. SSE events
 * invalidate the matching keys (src/sse/invalidation.ts), so `staleTime` can be generous; the
 * polling intervals are a fallback for when the stream is down.
 */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useWriteAccess } from '../access';
import { apiGet, apiPost, isApiError, type GetQuery } from '../client';
import { queryKeys } from '../queryKeys';
import type { AssessmentCreate, TimelineType } from '../types';

/** RFC 3339 in UTC without milliseconds, the form core stores (docs/specs/api.md). */
export function toRfc3339(date: Date): string {
  return date.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function useOverview() {
  return useQuery({
    queryKey: queryKeys.overview,
    queryFn: ({ signal }) => apiGet('/api/v1/overview', { signal }),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
}

// ------------------------------------------------------------------ nodes

export function useNodes() {
  return useQuery({
    queryKey: queryKeys.nodes.list(),
    queryFn: ({ signal }) => apiGet('/api/v1/nodes', { query: { limit: 500 }, signal }),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
}

export function useNode(name: string) {
  return useQuery({
    queryKey: queryKeys.nodes.detail(name),
    queryFn: ({ signal }) => apiGet('/api/v1/nodes/{name}', { params: { name }, signal }),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
}

// ------------------------------------------------------------------ findings and KB

export function useFinding(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.findings.detail(id),
    queryFn: ({ signal }) => apiGet('/api/v1/findings/{finding_id}', { params: { finding_id: id }, signal }),
    enabled,
    staleTime: 60_000,
  });
}

/** KB entry summaries, for the target versions the KB covers. */
export function useKbEntries() {
  return useQuery({
    queryKey: queryKeys.kb.list(),
    queryFn: ({ signal }) => apiGet('/api/v1/kb', { query: { limit: 500 }, signal }),
    staleTime: 10 * 60_000,
  });
}

// ------------------------------------------------------------------ assessments

export function useAssessments() {
  return useQuery({
    queryKey: queryKeys.assessments.list(),
    queryFn: ({ signal }) => apiGet('/api/v1/assessments', { query: { limit: 100 }, signal }),
    staleTime: 30_000,
  });
}

const RUNNING_POLL_MS = 3_000;

/**
 * One assessment with its findings. While it is pending or running it polls as well as listening
 * for SSE. `justCreated`: the controller writes the row shortly after the POST, so a 404 is
 * retried for a minute instead of failing.
 */
export function useAssessment(id: string | null, { justCreated = false }: { justCreated?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.assessments.detail(id ?? ''),
    queryFn: ({ signal }) =>
      apiGet('/api/v1/assessments/{assessment_id}', { params: { assessment_id: id ?? '' }, signal }),
    enabled: id !== null && id !== '',
    staleTime: 30_000,
    retry: (count, error) => justCreated && isApiError(error) && error.notFound && count < 20,
    retryDelay: RUNNING_POLL_MS,
    refetchInterval: (query) => {
      const phase = query.state.data?.phase;
      return phase === 'Pending' || phase === 'Running' ? RUNNING_POLL_MS : false;
    },
  });
}

/**
 * POST /api/v1/assessments. A 403 `writes-disabled` (auth mode `none`) marks writes as disabled
 * for the session, so write controls turn off.
 */
export function useCreateAssessment() {
  const queryClient = useQueryClient();
  const { markWritesDisabled } = useWriteAccess();
  return useMutation({
    mutationFn: (body: AssessmentCreate) => apiPost('/api/v1/assessments', body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.assessments.all }),
    onError: (error) => {
      if (isApiError(error) && error.writesDisabled) markWritesDisabled();
    },
  });
}

// ------------------------------------------------------------------ timeline and changes

/** Timeline types with a store today (docs/specs/api.md, "Phasing"). */
export const LIVE_TIMELINE_TYPES = ['change', 'finding', 'incident', 'remediation', 'detection', 'step', 'event'] as const satisfies readonly TimelineType[];

export type ActorFilter = 'user,unknown' | 'user' | 'unknown' | 'all';

export interface TimelineParams {
  /** Window size, ending now. */
  windowHours: number;
  types: readonly TimelineType[];
  actor: ActorFilter;
}

const TIMELINE_PAGE = 100;

/**
 * GET /api/v1/timeline for the last `windowHours`, newest first, with "load older" paging.
 * `from` is computed when the page is fetched, so a refetch moves the window forward.
 */
export function useTimeline(params: TimelineParams) {
  return useInfiniteQuery({
    queryKey: queryKeys.timeline.list(params),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/timeline', {
        query: {
          from: toRfc3339(new Date(Date.now() - params.windowHours * 3_600_000)),
          types: params.types.join(','),
          actor: params.actor,
          limit: TIMELINE_PAGE,
          cursor: pageParam ?? undefined,
        },
        signal,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}

/**
 * Change records for the same window, so the timeline can show each change's tool, summary and
 * diff without one request per row. Records beyond this page are fetched on demand (useChange).
 */
export function useChanges(params: Pick<TimelineParams, 'windowHours' | 'actor'>, enabled = true) {
  const query: GetQuery<'/api/v1/changes'> = { actor: params.actor, limit: 500 };
  return useQuery({
    queryKey: queryKeys.changes.list(params),
    queryFn: ({ signal }) =>
      apiGet('/api/v1/changes', {
        query: { ...query, from: toRfc3339(new Date(Date.now() - params.windowHours * 3_600_000)) },
        signal,
      }),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}

export function useChange(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.changes.detail(id),
    queryFn: ({ signal }) => apiGet('/api/v1/changes/{change_id}', { params: { change_id: id }, signal }),
    enabled,
    staleTime: Infinity,
  });
}

export interface ObjectChangesParams {
  /** `""` selects cluster-scoped objects. */
  namespace: string;
  kind: string;
  name: string;
  /** Window size, ending now. */
  windowHours: number;
  actor: ActorFilter;
}

/**
 * Change records for one object (`GET /api/v1/changes?namespace=&kind=&name=`), newest first. The
 * workload and node pages use it for "Recent changes"; `change.recorded` invalidates `changes`.
 */
export function useObjectChanges(params: ObjectChangesParams) {
  return useQuery({
    queryKey: queryKeys.changes.list(params),
    queryFn: ({ signal }) =>
      apiGet('/api/v1/changes', {
        query: {
          namespace: params.namespace,
          kind: params.kind,
          name: params.name,
          actor: params.actor,
          from: toRfc3339(new Date(Date.now() - params.windowHours * 3_600_000)),
          limit: 50,
        },
        signal,
      }),
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}
