import { Button, Column, Grid, InlineLoading, Link, Select, SelectItem, TextInput } from '@carbon/react';
import { useMemo, useState, type ReactNode } from 'react';
import { Link as RouterLink, useSearchParams } from 'react-router';

import { useWorkloads } from '../../api/hooks/workloads';
import type { Workload } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable } from '../../components/data/KpTable';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { Section } from '../../components/data/Section';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { EmptyValue, Mono, Num } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { PageHeader } from '../../components/shell/PageHeader';
import { workloadHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { WorkloadStatusLabel } from './WorkloadLabels';
import {
  imageSummary,
  isWorkloadKind,
  isWorkloadStatus,
  jobText,
  replicasShort,
  shortImage,
  WORKLOAD_KINDS,
  WORKLOAD_STATUS,
  WORKLOAD_STATUSES,
} from './workloadModel';

/** The filters live in the URL, so a link can open a filtered list. Unknown values are ignored. */
function readFilters(params: URLSearchParams) {
  const kind = params.get('kind');
  const status = params.get('status');
  return {
    namespace: params.get('namespace') ?? '',
    kind: isWorkloadKind(kind) ? kind : '',
    status: isWorkloadStatus(status) ? status : '',
  };
}

function WorkloadsTable({ workloads, now, empty, view }: { workloads: readonly Workload[]; now: number; empty: ReactNode; view: string }) {
  return (
    <KpTable<Workload>
      label="Workloads"
      rows={workloads}
      rowKey={(w) => w.key}
      cardsBelowMd
      cardTitleKey="workload"
      live={{ noun: 'workload', view }}
      columns={[
        {
          key: 'workload',
          header: 'Workload',
          sortValue: (w) => `${w.namespace}/${w.name}`,
          render: (w) => {
            const href = workloadHref(w.key);
            return (
              <span className="kp-cell-stack">
                {href ? (
                  <Link as={RouterLink} to={href}>
                    {w.name}
                  </Link>
                ) : (
                  w.name
                )}
                <span className="kp-muted">
                  {w.kind} in <Mono>{w.namespace}</Mono>
                </span>
              </span>
            );
          },
        },
        {
          key: 'status',
          header: 'Status',
          sortValue: (w) => WORKLOAD_STATUS[w.status].label,
          render: (w) => <WorkloadStatusLabel status={w.status} />,
        },
        {
          key: 'replicas',
          header: 'Replicas',
          sortValue: (w) => (w.replicas ? w.replicas.available / Math.max(1, w.replicas.desired) : null),
          render: (w) => {
            const short = replicasShort(w);
            const text = short ? `${short} available` : jobText(w);
            return text ? <Num value={text} /> : <EmptyValue label="Not reported" />;
          },
        },
        {
          key: 'pods',
          header: 'Pods ready',
          sortValue: (w) => (w.pods.total === 0 ? null : w.pods.ready / w.pods.total),
          render: (w) => <Num value={`${w.pods.ready} of ${w.pods.total}`} />,
        },
        { key: 'restarts', header: 'Restarts', sortValue: (w) => w.pods.restarts, render: (w) => <Num value={w.pods.restarts} /> },
        {
          key: 'images',
          header: 'Image',
          render: (w) => {
            const { first, more } = imageSummary(w);
            return first ? (
              <span className="kp-cell-stack">
                <Mono>{shortImage(first)}</Mono>
                {more > 0 ? <span className="kp-muted">{`and ${more} more`}</span> : null}
              </span>
            ) : (
              <EmptyValue label="No images" />
            );
          },
        },
        { key: 'findings', header: 'Open findings', sortValue: (w) => w.open_findings, render: (w) => <Num value={w.open_findings} /> },
        { key: 'incidents', header: 'Open incidents', sortValue: (w) => w.open_incidents, render: (w) => <Num value={w.open_incidents} /> },
        {
          key: 'created',
          header: 'Created',
          sortValue: (w) => w.created_at,
          sortLabels: ['oldest first', 'newest first'],
          render: (w) => <Timestamp iso={w.created_at} relativeTo={now} missing="Not reported" />,
        },
      ]}
      empty={empty}
    />
  );
}

/**
 * Route `/workloads` (docs/specs/ui-design.md, "Workloads"): the top-level workloads of core's
 * cluster cache with namespace and kind filters (applied by core) and a status filter (applied to
 * the loaded rows: core has no status filter), cursor paging and a link to each detail page.
 */
export function WorkloadsView() {
  const [params, setParams] = useSearchParams();
  const filters = readFilters(params);
  // The namespace is applied when the field is committed (Enter or leaving it), not on every key.
  const [namespaceText, setNamespaceText] = useState(filters.namespace);
  const now = useNow(10_000);
  const list = useWorkloads({ namespace: filters.namespace, kind: filters.kind });
  const loaded = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const rows = useMemo(() => (filters.status ? loaded.filter((w) => w.status === filters.status) : loaded), [loaded, filters.status]);

  function setFilter(name: 'namespace' | 'kind' | 'status', value: string) {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(name, value);
        else next.delete(name);
        return next;
      },
      { replace: true },
    );
  }
  const active = [filters.namespace, filters.kind, filters.status].filter(Boolean).length;
  const filtered = active > 0;

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Workloads"
          description="Deployments, StatefulSets, DaemonSets, Jobs and CronJobs from core's cluster cache, with their status, pods and open findings and incidents."
        />
        <Section id="workloads" title="All workloads" description="Ordered by namespace, kind and name. Open one for its pods, conditions, changes and events.">
          <ResponsiveFilters label="Workload filters" active={active}>
            <TextInput
              id="kp-workloads-namespace"
              labelText="Namespace"
              size="sm"
              placeholder="All namespaces"
              value={namespaceText}
              onChange={(e) => setNamespaceText(e.target.value)}
              onBlur={() => setFilter('namespace', namespaceText.trim())}
              onKeyDown={(e) => {
                if (e.key === 'Enter') setFilter('namespace', namespaceText.trim());
              }}
              helperText="Exact name. Press Enter to apply."
            />
            <Select id="kp-workloads-kind" labelText="Kind" size="sm" value={filters.kind} onChange={(e) => setFilter('kind', e.target.value)}>
              <SelectItem value="" text="All kinds" />
              {WORKLOAD_KINDS.map((k) => (
                <SelectItem key={k} value={k} text={k} />
              ))}
            </Select>
            <Select
              id="kp-workloads-status"
              labelText="Status"
              size="sm"
              value={filters.status}
              onChange={(e) => setFilter('status', e.target.value)}
              helperText="Applies to the rows loaded so far."
            >
              <SelectItem value="" text="Any status" />
              {WORKLOAD_STATUSES.map((s) => (
                <SelectItem key={s} value={s} text={WORKLOAD_STATUS[s].label} />
              ))}
            </Select>
          </ResponsiveFilters>
          <DataNotices query={list} what="workloads" />
          <Loads pending={list.isPending} skeleton={<TableLoading what="workloads" columns={['Workload', 'Status', 'Replicas', 'Pods ready', 'Restarts', 'Open findings']} rows={4} />}>
            {list.data ? (
              <>
                <WorkloadsTable
                  workloads={rows}
                  now={now}
                  view={viewOf(list, filters)}
                  empty={
                    <EmptyState title={filtered ? 'No workloads match these filters' : 'No workloads yet'}>
                      {filters.status && loaded.length > 0 && list.hasNextPage
                        ? 'None of the rows loaded so far has this status. Load more rows, or choose another status.'
                        : filtered
                          ? 'Change or clear a filter to see more.'
                          : "Core's cluster cache holds no workload yet: it is still syncing, or the cluster has none."}
                    </EmptyState>
                  }
                />
                {list.hasNextPage ? (
                  <Button kind="tertiary" size="md" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
                    {list.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load more workloads'}
                  </Button>
                ) : null}
              </>
            ) : null}
          </Loads>
        </Section>
      </Column>
    </Grid>
  );
}
