/**
 * What a list that this browser has loaded already says about one item, so that the item's page opens
 * with its real title (docs/specs/ui-design.md, "Motion", Loading). Nothing is asked for here.
 */
import { useQueryClient, type QueryClient, type QueryKey } from '@tanstack/react-query';

import { queryKeys } from '../queryKeys';
import type { Finding, IncidentSummary, KbEntrySummary, Rollout } from '../types';

interface Listed<T> {
  items?: readonly T[];
  pages?: readonly { items: readonly T[] }[];
}

function known<T extends { id: string }>(client: QueryClient, lists: QueryKey, id: string): T | undefined {
  for (const [, data] of client.getQueriesData<Listed<T>>({ queryKey: lists })) {
    const found = (data?.pages?.flatMap((page) => page.items) ?? data?.items ?? []).find((item) => item.id === id);
    if (found) return found;
  }
  return undefined;
}

export function useKnownIncident(id: string): IncidentSummary | undefined {
  return known<IncidentSummary>(useQueryClient(), queryKeys.incidents.list({}), id);
}

export function useKnownRollout(id: string): Rollout | undefined {
  return known<Rollout>(useQueryClient(), queryKeys.rollouts.list({}), id);
}

/** The title of a finding: its KB entry's, or the entry's id. */
export function useKnownFindingTitle(id: string): string | undefined {
  const client = useQueryClient();
  const finding = known<Finding>(client, queryKeys.findings.list({}), id);
  if (!finding) return undefined;
  const kb = client.getQueryData<Listed<KbEntrySummary>>(queryKeys.kb.list());
  return kb?.items?.find((entry) => entry.id === finding.kb_id)?.title ?? finding.kb_id;
}
