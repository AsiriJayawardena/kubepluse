/**
 * Which queries an SSE event invalidates (dashboard-ui skill, "Data and state"):
 *
 * - `finding.*`: the findings, the overview, assessments (their findings), nodes (open counts), the timeline
 * - `assessment.updated`: assessments and the overview
 * - `change.recorded`: the timeline and changes, plus the node when the object is a Node
 * - `agent.silent` / `agent.recovered`: the overview and the node
 * - `rollout.updated`, `recommendation.changed`: rollouts and the overview
 * - `incident.*`, `analysis.updated`: incidents and the overview
 * - `detection.created`: detections, the overview, the timeline, the nodes list and that node (never series)
 * - `remediation.updated`: remediations and findings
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
        queryKeys.timeline.all,
      ];
    case 'assessment.updated':
      return [queryKeys.overview, queryKeys.assessments.all];
    case 'change.recorded': {
      const object = field(event.data, 'object');
      const node = object ? nodeNameOf(object) : null;
      return [queryKeys.timeline.all, queryKeys.changes.all, ...(node ? nodeKeys(node) : [])];
    }
    case 'agent.silent':
    case 'agent.recovered':
      return [queryKeys.overview, ...nodeKeys(field(event.data, 'node'))];
    case 'rollout.updated':
    case 'recommendation.changed':
      return [queryKeys.overview, queryKeys.rollouts.all];
    case 'incident.opened':
    case 'incident.updated':
    case 'incident.resolved':
    case 'analysis.updated':
      return [queryKeys.overview, queryKeys.incidents.all];
    case 'detection.created': {
      // Never the series queries: markers come from the detections list, and refetching a series
      // would redraw its chart.
      const node = field(event.data, 'entity_kind') === 'node' ? field(event.data, 'entity') : null;
      return [queryKeys.detections.all, queryKeys.overview, queryKeys.timeline.all, ...nodeKeys(node)];
    }
    case 'remediation.updated':
      return [queryKeys.remediations.all, queryKeys.findings.all];
    default:
      return [];
  }
}

export function applyInvalidations(queryClient: QueryClient, event: StreamEvent): void {
  for (const queryKey of invalidationsFor(event)) {
    void queryClient.invalidateQueries({ queryKey });
  }
}
