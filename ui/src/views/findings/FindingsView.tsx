import { Button, Column, Grid, InlineLoading, Select, SelectItem } from '@carbon/react';
import { useMemo, useState } from 'react';

import { useFindings, type FindingListFilters } from '../../api/hooks/findings';
import type { Severity } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { viewOf } from '../../components/data/viewOf';
import { PageHeader } from '../../components/shell/PageHeader';
import { SEVERITIES, SEVERITY_LABEL } from '../../components/status/severity';
import { CLUSTER_SCOPED, filterChoices } from '../readiness/readinessModel';
import { FindingsTable } from './FindingsTable';

type StatusFilter = NonNullable<FindingListFilters['status']>;

const STATUSES: readonly { value: StatusFilter; label: string }[] = [
  { value: 'open', label: 'Open' },
  { value: 'resolved', label: 'Resolved' },
  { value: 'all', label: 'Open and resolved' },
];

/** The severities at or above `min`, highest first. */
function atOrAbove(min: Severity | 'all'): Severity[] | undefined {
  if (min === 'all') return undefined;
  return SEVERITIES.slice(0, SEVERITIES.indexOf(min) + 1);
}

/**
 * Route `/findings`: findings across assessments and detections, filtered on the server by
 * severity, status, namespace and kind, with cursor paging. The table is the same grouped
 * `FindingsTable` the readiness page uses (cards below lg). Updates live from SSE `finding.*`.
 */
export function FindingsView() {
  const [minSeverity, setMinSeverity] = useState<Severity | 'all'>('all');
  const [status, setStatus] = useState<StatusFilter>('open');
  const [namespace, setNamespace] = useState('all');
  const [kind, setKind] = useState('all');

  const filters = useMemo<FindingListFilters>(
    () => ({
      severity: atOrAbove(minSeverity),
      status,
      namespace: namespace === 'all' ? undefined : namespace,
      kind: kind === 'all' ? undefined : kind,
    }),
    [minSeverity, status, namespace, kind],
  );
  const query = useFindings(filters);
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);

  // The namespace and kind menus list what has been seen so far, across filters, so choosing one
  // doesn't remove the others. Adjusted during render, not in an effect.
  const [seen, setSeen] = useState<{ namespaces: string[]; kinds: string[] }>({ namespaces: [], kinds: [] });
  const choices = filterChoices(items);
  if (choices.namespaces.some((n) => !seen.namespaces.includes(n)) || choices.kinds.some((k) => !seen.kinds.includes(k))) {
    setSeen({
      namespaces: [...new Set([...seen.namespaces, ...choices.namespaces])].sort((a, b) => (a === CLUSTER_SCOPED ? -1 : b === CLUSTER_SCOPED ? 1 : a.localeCompare(b))),
      kinds: [...new Set([...seen.kinds, ...choices.kinds])].sort(),
    });
  }

  const narrowed = minSeverity !== 'all' || namespace !== 'all' || kind !== 'all';
  const activeFilters = [minSeverity !== 'all', status !== 'open', namespace !== 'all', kind !== 'all'].filter(Boolean).length;

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Findings"
          description="What the upgrade analysis found about your cluster, with the evidence behind each finding. Updates live."
        />
        <ResponsiveFilters label="Finding filters" active={activeFilters}>
          <Select
            id="kp-findings-severity"
            labelText="Severity"
            size="sm"
            value={minSeverity}
            onChange={(e) => setMinSeverity(e.target.value as Severity | 'all')}
          >
            <SelectItem value="all" text="All" />
            {SEVERITIES.filter((s) => s !== 'info').map((s) => (
              <SelectItem key={s} value={s} text={s === 'critical' ? 'Critical' : `${SEVERITY_LABEL[s]} and above`} />
            ))}
          </Select>
          <Select id="kp-findings-status" labelText="Status" size="sm" value={status} onChange={(e) => setStatus(e.target.value as StatusFilter)}>
            {STATUSES.map((s) => (
              <SelectItem key={s.value} value={s.value} text={s.label} />
            ))}
          </Select>
          <Select id="kp-findings-namespace" labelText="Namespace" size="sm" value={namespace} onChange={(e) => setNamespace(e.target.value)}>
            <SelectItem value="all" text="All" />
            {seen.namespaces.map((ns) => (
              <SelectItem key={ns || '(cluster)'} value={ns} text={ns === CLUSTER_SCOPED ? 'Cluster-scoped' : ns} />
            ))}
          </Select>
          <Select id="kp-findings-kind" labelText="Kind" size="sm" value={kind} onChange={(e) => setKind(e.target.value)}>
            <SelectItem value="all" text="All" />
            {seen.kinds.map((k) => (
              <SelectItem key={k} value={k} text={k} />
            ))}
          </Select>
        </ResponsiveFilters>
        <DataNotices query={query} what="findings" />
        <Loads pending={query.isPending} skeleton={<TableLoading what="findings" columns={['Severity', 'Finding', 'Object', 'Field', 'Message']} rows={4} />}>
          {query.data ? (
            <>
              <FindingsTable
                label="Findings"
                findings={items}
                showStatus={status !== 'open'}
                view={viewOf(query, filters)}
                empty={
                  <EmptyState title={narrowed || status !== 'open' ? 'No findings match these filters' : 'No open findings'}>
                    {narrowed || status !== 'open'
                      ? 'Change or clear the filters to see more.'
                      : 'Nothing needs attention. Run an assessment on the Upgrade readiness page to check a target version.'}
                  </EmptyState>
                }
              />
              {query.hasNextPage ? (
                <Button kind="tertiary" size="md" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                  {query.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load more findings'}
                </Button>
              ) : null}
            </>
          ) : null}
        </Loads>
      </Column>
    </Grid>
  );
}
