/**
 * Which queries an SSE event invalidates (dashboard-ui skill, "Data and state"):
 *
 * - `finding.*`: the findings, the overview, assessments (their findings), nodes (open counts), the timeline
 * - `assessment.updated`: assessments and the overview
 * - `change.recorded`: the timeline and changes, plus the node when the object is a Node
 * - `agent.silent` / `agent.recovered`: the overview and the node
 * - `rollout.updated`: rollouts (lists, the watched one, details, their detections) and the overview, plus
 *   the timeline (a new step is a timeline item); never the cohort series
 * - `recommendation.changed`: rollouts and the overview
 * - `incident.*`: incidents (lists, a node's open incidents, the incident) and the overview, plus the timeline
 *   (an incident opening, re-opening or resolving is a timeline item)
 * - `analysis.updated`: that analysis job (every job when the event names none), incidents and the overview
 * - `detection.created`: detections, that rollout's detections (only when `rollout_id` is set), the overview,
 *   the timeline, the nodes list and that node (never series)
 * - `remediation.updated`: remediations and findings
 * - `settings.changed`: the settings view and About (another operator changed a runtime override)
 * - `finding.*`, `incident.*` and `change.recorded` also refresh the workloads (open counts, status)
 * - `finding.*`, `incident.*`, `rollout.updated` and `recommendation.changed` also refresh the map, which has no
 *   event of its own
 *
 * Event data is untrusted input; fields are read defensively.
 */
import type { QueryClient, QueryKey } from '@tanstack/react-query';

import { queryKeys } from '../api/queryKeys';
import { nodeNameOf } from '../lib/objects';
import type { StreamEvent } from './stream';

function field(data: unknown, name: string): string | null {
  if (typeof data !== 'object' || data === null) return null;
  const value = (data as Record<string, unknown>)[name];
  return typeof value === 'string' && value !== '' ? value : null;
}

function nodeKeys(node: string | null): QueryKey[] {
  return node ? [queryKeys.nodes.list(), queryKeys.nodes.detail(node)] : [queryKeys.nodes.all];
}

export function invalidationsFor(event: StreamEvent): QueryKey[] {
  switch (event.type) {
    case 'finding.created':
    case 'finding.resolved':
      return [
        queryKeys.overview,
        queryKeys.findings.all,
        queryKeys.assessments.all,
        queryKeys.nodes.all,
        queryKeys.workloads.all,
        queryKeys.timeline.all,
        queryKeys.map.all,
      ];
    case 'assessment.updated':
      return [queryKeys.overview, queryKeys.assessments.all];
    case 'change.recorded': {
      const object = field(event.data, 'object');
      const node = object ? nodeNameOf(object) : null;
      return [queryKeys.timeline.all, queryKeys.changes.all, queryKeys.workloads.all, ...(node ? nodeKeys(node) : [])];
    }
    case 'agent.silent':
    case 'agent.recovered':
      return [queryKeys.overview, ...nodeKeys(field(event.data, 'node'))];
    case 'rollout.updated':
      return [queryKeys.overview, queryKeys.rollouts.all, queryKeys.timeline.all, queryKeys.map.all];
    case 'recommendation.changed':
      return [queryKeys.overview, queryKeys.rollouts.all, queryKeys.map.all];
    case 'incident.opened':
    case 'incident.updated':
    case 'incident.resolved':
      return [queryKeys.overview, queryKeys.incidents.all, queryKeys.workloads.all, queryKeys.timeline.all, queryKeys.map.all];
    case 'analysis.updated': {
      // The job itself (all jobs when the event names none), its incident's `analyses` list, the overview.
      const id = field(event.data, 'id');
      return [queryKeys.overview, queryKeys.incidents.all, id ? queryKeys.analyses.detail(id) : queryKeys.analyses.all];
    }
    case 'detection.created': {
      // Never the series queries: markers come from the detections list, and refetching a series
      // would redraw its chart.
      const node = field(event.data, 'entity_kind') === 'node' ? field(event.data, 'entity') : null;
      // A detection tied to a rollout belongs in that rollout's list only; `rollout_id` is null
      // outside a rollout, and then no rollout's list changes.
      const rollout = field(event.data, 'rollout_id');
      return [
        queryKeys.detections.all,
        ...(rollout ? [queryKeys.rollouts.detectionsOf(rollout)] : []),
        queryKeys.overview,
        queryKeys.timeline.all,
        ...nodeKeys(node),
      ];
    }
    case 'remediation.updated':
      return [queryKeys.remediations.all, queryKeys.findings.all];
    case 'fix.updated':
      return [queryKeys.overview, queryKeys.fixes.all, queryKeys.timeline.all];
    case 'settings.changed':
      return [queryKeys.settings, queryKeys.about, queryKeys.fixes.policy()];
    default:
      return [];
  }
}

export function applyInvalidations(queryClient: QueryClient, event: StreamEvent): void {
  for (const queryKey of invalidationsFor(event)) {
    void queryClient.invalidateQueries({ queryKey });
  }
}

/** How long a burst of events is coalesced before each affected query key is refetched once. */
export const INVALIDATION_DELAY_MS = 1000;

export interface InvalidationBatcher {
  /** Queue the event's keys; each key not already waiting starts its own timer. */
  push(event: StreamEvent): void;
  /** Drop pending invalidations (the stream stopped or the provider unmounted). */
  cancel(): void;
}

/**
 * Coalesces invalidations per query key. The first event naming a key starts a trailing timer for
 * that key; further events naming it while the timer runs add nothing, so a burst (a detection
 * window flagging N nodes) causes one refetch per key, at most once per `delayMs`, and a steady
 * stream cannot postpone a refetch forever. Keys are independent. Which keys an event names is
 * still `invalidationsFor`, so series queries are never invalidated.
 */
export function createInvalidationBatcher(queryClient: QueryClient, delayMs = INVALIDATION_DELAY_MS): InvalidationBatcher {
  const timers = new Map<string, ReturnType<typeof setTimeout>>();
  return {
    push(event) {
      for (const queryKey of invalidationsFor(event)) {
        const id = JSON.stringify(queryKey);
        if (timers.has(id)) continue;
        timers.set(
          id,
          setTimeout(() => {
            timers.delete(id);
            void queryClient.invalidateQueries({ queryKey });
          }, delayMs),
        );
      }
    },
    cancel() {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    },
  };
}
