/**
 * The cluster map (docs/specs/api.md, "Map"). It has no event of its own: the page asks every few
 * seconds while it is visible, and at once after an incident, finding or rollout event
 * (src/sse/invalidation.ts). Core answers 304 when nothing changed, and the browser then gives the
 * answer it kept.
 */
import { keepPreviousData, replaceEqualDeep, useQuery } from '@tanstack/react-query';

import { apiGet } from '../client';
import { queryKeys } from '../queryKeys';
import type { ClusterMap } from '../types';

export const MAP_POLL_MS = 5_000;
/** The most that core sends in one list. The first of them are those that need attention. */
export const MOST_LISTED = 500;

/** The parts of a list that did not change stay the same objects, wherever they stand in it now. */
function keepList<T>(before: readonly T[], next: T[], keyOf: (part: T) => string): T[] {
  const known = new Map(before.map((part) => [keyOf(part), part]));
  const kept = next.map((part) => {
    const old = known.get(keyOf(part));
    return old === undefined ? part : (replaceEqualDeep(old, part) as T);
  });
  return kept.length === before.length && kept.every((part, i) => part === before[i]) ? (before as T[]) : kept;
}

/**
 * The next answer with everything that did not change taken from the one before, so only the boxes
 * that changed are drawn again. An unchanged `revision` is the same answer.
 */
export function keepUnchanged(before: ClusterMap | undefined, next: ClusterMap): ClusterMap {
  if (!before) return next;
  if (before.revision === next.revision) return before;
  return {
    ...next,
    nodes: keepList(before.nodes, next.nodes, (n) => n.name),
    groups: keepList(before.groups, next.groups, (g) => g.key),
    apps: keepList(before.apps, next.apps, (a) => a.key),
    ways: keepList(before.ways, next.ways, (w) => w.key),
    guards: keepList(before.guards, next.guards, (g) => g.key),
    selections: keepList(before.selections, next.selections, (s) => `${s.object}#${s.field ?? ''}`),
    pods: keepList(before.pods, next.pods, (p) => `${p.namespace}/${p.name}`),
  };
}

export function useClusterMap() {
  return useQuery({
    queryKey: queryKeys.map.cluster(),
    queryFn: ({ signal }) => apiGet('/api/v1/map', { signal }),
    staleTime: MAP_POLL_MS / 2,
    refetchInterval: MAP_POLL_MS,
    structuralSharing: (before, next) => keepUnchanged(before as ClusterMap | undefined, next as ClusterMap),
  });
}

/** The pods of one node or app of a large cluster, whose map leaves most pods out. */
export function useMapPods(part: { node: string } | { app: string } | null) {
  return useQuery({
    queryKey: queryKeys.map.pods(part ?? {}),
    queryFn: ({ signal }) => apiGet('/api/v1/map/pods', { query: { ...part, limit: MOST_LISTED }, signal }),
    enabled: part !== null,
    staleTime: MAP_POLL_MS / 2,
    refetchInterval: MAP_POLL_MS,
  });
}

/** The nodes of one zone and node pool, `<zone>/<pool>`. Those of the last one stay until the next have come. */
export function useMapNodes(group: string | null) {
  return useQuery({
    queryKey: queryKeys.map.nodes(group ?? ''),
    queryFn: ({ signal }) => apiGet('/api/v1/map/nodes', { query: { group: group ?? '', limit: MOST_LISTED }, signal }),
    enabled: group !== null,
    placeholderData: keepPreviousData,
    staleTime: MAP_POLL_MS / 2,
    refetchInterval: MAP_POLL_MS,
  });
}
