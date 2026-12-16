import { useMemo } from 'react';

import { useKbEntries } from '../../api/hooks';
import type { KbEntrySummary } from '../../api/types';

/** KB entry summaries by id, for titles and components. Empty until the KB list loads. */
export function useKbIndex(): ReadonlyMap<string, KbEntrySummary> {
  const kb = useKbEntries();
  return useMemo(() => new Map((kb.data?.items ?? []).map((entry) => [entry.id, entry])), [kb.data]);
}
