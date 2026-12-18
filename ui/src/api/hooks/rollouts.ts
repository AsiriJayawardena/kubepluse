/**
 * Rollouts (`/api/v1/rollouts`, docs/specs/api.md "Rollouts"). SSE `rollout.updated` and
 * `recommendation.changed` invalidate `rollouts` (src/sse/invalidation.ts). Core scores a watched
 * rollout every window but only sends an event when the action changes, so the watched rollout
 * also polls as a fallback, to keep its risk current.
 */
import { keepPreviousData, useInfiniteQuery, useQueries, useQuery } from '@tanstack/react-query';

import { stepForSeconds } from '../../lib/timeWindow';
import { apiGet, isApiError } from '../client';
import type { Detection } from '../detections';
import { queryKeys } from '../queryKeys';
import type { Rollout } from '../types';

/** The phase filter: one phase, ended (completed or aborted), or every rollout. */
export type RolloutPhaseFilter = 'all' | 'Watching' | 'Completed' | 'Aborted' | 'Completed,Aborted';

export type RolloutDetectionMode = 'baseline' | 'cohort' | 'step';

const PAGE = 20;
const DETECTIONS_PAGE = 50;
/** Every window changes a watched rollout's risk; events only report action changes. */
export const WATCHING_POLL_MS = 30_000;

export function useRollouts(phase: RolloutPhaseFilter) {
  return useInfiniteQuery({
    queryKey: queryKeys.rollouts.list({ phase }),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/rollouts', { query: { phase, limit: PAGE, cursor: pageParam ?? undefined }, signal }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}

/**
 * The rollout core watches (phase `Watching`; core watches one at a time), or null when there is
 * none. Used by the overview tile and the top of the rollouts page.
 */
export function useActiveRollout(enabled = true) {
  return useQuery({
    queryKey: queryKeys.rollouts.active(),
    queryFn: async ({ signal }) =>
      (await apiGet('/api/v1/rollouts', { query: { phase: 'Watching', limit: 1 }, signal })).items[0] ?? null,
    enabled,
    staleTime: 15_000,
    refetchInterval: WATCHING_POLL_MS,
  });
}

/** One rollout with its context (steps, cohort members) and recommendation history. */
export function useRollout(id: string) {
  return useQuery({
    queryKey: queryKeys.rollouts.detail(id),
    queryFn: ({ signal }) => apiGet('/api/v1/rollouts/{rollout_id}', { params: { rollout_id: id }, signal }),
    enabled: id !== '',
    staleTime: 15_000,
    refetchInterval: (query) => (query.state.data?.phase === 'Watching' ? WATCHING_POLL_MS : false),
  });
}

export interface RolloutDetectionFilters {
  mode?: RolloutDetectionMode;
  step_id?: string;
}

/** Detections tied to a rollout, newest first, with cursor paging. */
export function useRolloutDetections(id: string, filters: RolloutDetectionFilters) {
  return useInfiniteQuery({
    queryKey: queryKeys.rollouts.detections(id, filters),
    queryFn: ({ pageParam, signal }) =>
      apiGet('/api/v1/rollouts/{rollout_id}/detections', {
        params: { rollout_id: id },
        query: { mode: filters.mode, step_id: filters.step_id, limit: DETECTIONS_PAGE, cursor: pageParam ?? undefined },
        signal,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
    enabled: id !== '',
    staleTime: 30_000,
  });
}

export interface DetectionsById {
  /** The loaded detections, in the order of the ids. The same array while nothing changes. */
  detections: Detection[];
  /** Ids still loading. */
  pending: string[];
  /** Ids that could not be loaded (gone after retention, or core unreachable). */
  failed: string[];
}

// Module-level, so useQueries keeps (and structurally shares) the combined result between renders.
function combineDetections(results: { data?: Detection; isPending: boolean; isError: boolean }[], ids: readonly string[]): DetectionsById {
  return {
    detections: results.flatMap((r) => (r.data ? [r.data] : [])),
    pending: ids.filter((_, i) => results[i]?.isPending),
    failed: ids.filter((_, i) => results[i]?.isError),
  };
}

/** Detections by id (a recommendation's reasons). A stored detection never changes. */
export function useDetectionsByIds(ids: readonly string[]): DetectionsById {
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: queryKeys.detections.detail(id),
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        apiGet('/api/v1/detections/{detection_id}', { params: { detection_id: id }, signal }),
      staleTime: Infinity,
    })),
    combine: (results) => combineDetections(results, ids),
  });
}

/**
 * Fallback for the reference period (core's default, 30 minutes) while the rollout detail has not
 * loaded or lacks `reference_seconds`. Normally `detail.reference_seconds` is used
 * (`preWindows` × `windowSeconds`; docs/specs/api.md "Rollouts"). Only used to size `step`: core
 * picks the window itself.
 */
const FALLBACK_REFERENCE_SECONDS = 30 * 60;
/** The longest window a series request covers (docs/specs/api.md, "Series catalogue"). */
const MAX_RANGE_SECONDS = 7 * 24 * 60 * 60;

/**
 * `step` (seconds) for a rollout's cohort series, so each cohort has at most MAX_POINTS (240)
 * points over the window core picks: the reference period before the start, through the end (or
 * now).
 */
export function cohortStep(
  rollout: Pick<Rollout, 'started_at' | 'ended_at'> & { reference_seconds?: number },
  nowMs: number,
): number {
  const start = Date.parse(rollout.started_at);
  const end = rollout.ended_at ? Date.parse(rollout.ended_at) : nowMs;
  const span = Number.isFinite(start) && Number.isFinite(end) ? Math.max(0, end - start) / 1_000 : 0;
  const reference = rollout.reference_seconds ?? FALLBACK_REFERENCE_SECONDS;
  return stepForSeconds(Math.min(span + reference, MAX_RANGE_SECONDS));
}

/**
 * One catalogue feature per cohort (medians), over core's default window for the rollout. Polls
 * while the rollout is watched (members and data move); an ended rollout's window is fixed. The
 * end time is part of the key, so the series is fetched once more when the rollout ends. A 501 (no
 * metrics store configured) stops polling.
 */
export function useRolloutCohorts(
  rollout: Pick<Rollout, 'id' | 'phase' | 'started_at' | 'ended_at'> & { reference_seconds?: number },
  feature: string,
  enabled = true,
) {
  const watching = rollout.phase === 'Watching';
  return useQuery({
    queryKey: [...queryKeys.series.cohorts(rollout.id, feature), rollout.ended_at ?? 'open'],
    queryFn: ({ signal }) =>
      apiGet('/api/v1/rollouts/{rollout_id}/cohorts', {
        params: { rollout_id: rollout.id },
        query: { feature, step: String(cohortStep(rollout, Date.now())) },
        signal,
      }),
    enabled: enabled && feature !== '',
    staleTime: 30_000,
    refetchInterval: (query) =>
      isApiError(query.state.error) && query.state.error.status === 501 ? false : watching ? WATCHING_POLL_MS : false,
  });
}
