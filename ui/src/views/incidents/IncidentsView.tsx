import { Button, Column, Grid, InlineLoading, Select, SelectItem } from '@carbon/react';
import { useMemo, useState, type ReactNode } from 'react';
import { useSearchParams } from 'react-router';

import { useIncidents, type IncidentFilters, type IncidentStateFilter } from '../../api/hooks/incidents';
import type { IncidentEntityKind, IncidentSeverity, IncidentSummary, IncidentType } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { Section } from '../../components/data/Section';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { viewOf } from '../../components/data/viewOf';
import { PageHeader } from '../../components/shell/PageHeader';
import { SEVERITY_LABEL } from '../../components/status/severity';
import { useNow } from '../../lib/useNow';
import { IncidentsTable } from './IncidentsTable';
import {
  entityNamespace,
  INCIDENT_SEVERITIES,
  INCIDENT_TYPE_LABEL,
  INCIDENT_TYPES,
  isIncidentSeverity,
  isIncidentType,
  severitiesAtOrAbove,
} from './incidentModel';

/** `open-first`: the default view, open incidents then resolved ones, as two lists. */
type StateChoice = 'open-first' | IncidentStateFilter;

const STATES: readonly { value: StateChoice; label: string }[] = [
  { value: 'open-first', label: 'Open first, then resolved' },
  { value: 'open', label: 'Open' },
  { value: 'resolved', label: 'Resolved' },
  { value: 'all', label: 'All, newest first' },
];

const ENTITY_KINDS: readonly { value: IncidentEntityKind; label: string }[] = [
  { value: 'workload', label: 'Workloads' },
  { value: 'node', label: 'Nodes' },
  { value: 'cluster', label: 'The cluster' },
];

const MAINTENANCE: readonly { value: 'all' | 'true' | 'false'; label: string }[] = [
  { value: 'all', label: 'All incidents' },
  { value: 'true', label: 'Only planned maintenance' },
  { value: 'false', label: 'Exclude planned maintenance' },
];

/** The namespace menu's value for `namespace=` (nodes and the cluster). */
const NO_NAMESPACE = '(none)';

/**
 * The filters, read from the URL so a link can open a filtered list (the overview tile links to
 * `/incidents?state=open&severity=critical`). `severity` is a minimum: that level and above.
 * Unknown values are ignored.
 */
function readFilters(params: URLSearchParams) {
  const state = params.get('state');
  const type = params.get('type');
  const severity = params.get('severity');
  const kind = params.get('entity_kind');
  const maintenance = params.get('maintenance');
  return {
    maintenance: maintenance === 'true' ? true : maintenance === 'false' ? false : undefined,
    state: (state === 'open' || state === 'resolved' || state === 'all' ? state : 'open-first') as StateChoice,
    type: isIncidentType(type) ? type : ('all' as const),
    minSeverity: isIncidentSeverity(severity) ? severity : ('all' as const),
    /** null: every namespace; "": nodes and the cluster. */
    namespace: params.get('namespace'),
    entityKind: ENTITY_KINDS.some((k) => k.value === kind) ? (kind as IncidentEntityKind) : ('all' as const),
  };
}

function itemsOf(data: { pages: { items: IncidentSummary[] }[] } | undefined): IncidentSummary[] {
  return data?.pages.flatMap((p) => p.items) ?? [];
}

type IncidentsQuery = ReturnType<typeof useIncidents>;

/** One list: its notices, a skeleton, the table and "Load older". */
function IncidentList({
  query,
  items,
  label,
  what,
  now,
  showState,
  empty,
  filters,
}: {
  query: IncidentsQuery;
  items: readonly IncidentSummary[];
  label: string;
  what: string;
  now: number;
  showState: boolean;
  empty: ReactNode;
  filters: unknown;
}) {
  return (
    <>
      <DataNotices query={query} what={what} />
      <Loads pending={query.isPending} skeleton={<TableLoading what={what} columns={['Severity', 'Incident', 'Likely cause', 'Confidence', 'Opened', 'Last signal']} rows={3} />}>
        {query.data ? (
          <>
            <IncidentsTable label={label} incidents={items} now={now} showState={showState} empty={empty} view={viewOf(query, filters)} />
            {query.hasNextPage ? (
              <Button kind="tertiary" size="md" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                {query.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load older incidents'}
              </Button>
            ) : null}
          </>
        ) : null}
      </Loads>
    </>
  );
}

const WHAT_OPENS =
  'KubePulse opens an incident when pods or a node keep failing for a while: image pulls, crash loops, out-of-memory kills, missing config, unschedulable pods, failing probes, a node down or under pressure, or a detection at investigate or above. Fixed rules name the likely cause and link the changes made just before.';

/**
 * Route `/incidents`: open incidents first, then resolved ones (or one list for the chosen state),
 * filtered by core on state, type, severity, namespace and entity kind, with cursor paging. The
 * filters live in the URL. Updates live from SSE `incident.*`.
 */
export function IncidentsView() {
  const [params, setParams] = useSearchParams();
  const { state, type, minSeverity, namespace, entityKind, maintenance } = readFilters(params);
  const now = useNow(10_000);

  const base = useMemo<Omit<IncidentFilters, 'state'>>(
    () => ({
      type: type === 'all' ? undefined : type,
      severity: severitiesAtOrAbove(minSeverity),
      namespace: namespace ?? undefined,
      entity_kind: entityKind === 'all' ? undefined : entityKind,
      maintenance,
    }),
    [type, minSeverity, namespace, entityKind, maintenance],
  );
  const openFirst = state === 'open-first';
  const primary = useIncidents({ ...base, state: openFirst ? 'open' : state });
  const resolved = useIncidents({ ...base, state: 'resolved' }, { enabled: openFirst });
  const primaryItems = useMemo(() => itemsOf(primary.data), [primary.data]);
  const resolvedItems = useMemo(() => (openFirst ? itemsOf(resolved.data) : []), [openFirst, resolved.data]);

  // The namespace menu lists what has been seen so far, across filters, so choosing one doesn't
  // remove the others. Adjusted during render, not in an effect.
  const [seen, setSeen] = useState<readonly string[]>([]);
  const found = [...primaryItems, ...resolvedItems].map((i) => entityNamespace(i.entity)).filter((ns) => ns !== '');
  if (namespace) found.push(namespace);
  if (found.some((ns) => !seen.includes(ns))) setSeen([...new Set([...seen, ...found])].sort());

  function setParam(name: string, value: string | null) {
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        if (value === null) next.delete(name);
        else next.set(name, value);
        return next;
      },
      { replace: true },
    );
  }

  const narrowed = type !== 'all' || minSeverity !== 'all' || namespace !== null || entityKind !== 'all' || maintenance !== undefined;
  const active = [!openFirst, type !== 'all', minSeverity !== 'all', namespace !== null, entityKind !== 'all', maintenance !== undefined].filter(Boolean).length;
  const matchHint = 'Change or clear the filters to see more.';

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Incidents"
          description="Everything about one failing workload or node, grouped, with the likely cause named by fixed rules and the changes made just before. Rollbacks are proposals: nothing here changes the cluster. Updates live."
        />
        <ResponsiveFilters label="Incident filters" active={active}>
          <Select
            id="kp-incidents-state"
            labelText="State"
            size="sm"
            value={state}
            onChange={(e) => setParam('state', e.target.value === 'open-first' ? null : e.target.value)}
          >
            {STATES.map((s) => (
              <SelectItem key={s.value} value={s.value} text={s.label} />
            ))}
          </Select>
          <Select
            id="kp-incidents-type"
            labelText="Type"
            size="sm"
            value={type}
            onChange={(e) => setParam('type', e.target.value === 'all' ? null : e.target.value)}
          >
            <SelectItem value="all" text="All types" />
            {INCIDENT_TYPES.map((t: IncidentType) => (
              <SelectItem key={t} value={t} text={INCIDENT_TYPE_LABEL[t]} />
            ))}
          </Select>
          <Select
            id="kp-incidents-severity"
            labelText="Severity"
            size="sm"
            value={minSeverity}
            onChange={(e) => setParam('severity', e.target.value === 'all' ? null : e.target.value)}
          >
            <SelectItem value="all" text="All" />
            {INCIDENT_SEVERITIES.filter((s) => s !== 'low').map((s: IncidentSeverity) => (
              <SelectItem key={s} value={s} text={s === 'critical' ? 'Critical' : `${SEVERITY_LABEL[s]} and above`} />
            ))}
          </Select>
          <Select
            id="kp-incidents-namespace"
            labelText="Namespace"
            size="sm"
            value={namespace === null ? 'all' : namespace === '' ? NO_NAMESPACE : namespace}
            onChange={(e) =>
              setParam('namespace', e.target.value === 'all' ? null : e.target.value === NO_NAMESPACE ? '' : e.target.value)
            }
          >
            <SelectItem value="all" text="All" />
            <SelectItem value={NO_NAMESPACE} text="No namespace: nodes and the cluster" />
            {seen.map((ns) => (
              <SelectItem key={ns} value={ns} text={ns} />
            ))}
          </Select>
          <Select
            id="kp-incidents-entity-kind"
            labelText="Entity"
            size="sm"
            value={entityKind}
            onChange={(e) => setParam('entity_kind', e.target.value === 'all' ? null : e.target.value)}
          >
            <SelectItem value="all" text="All" />
            {ENTITY_KINDS.map((k) => (
              <SelectItem key={k.value} value={k.value} text={k.label} />
            ))}
          </Select>
          <Select
            id="kp-incidents-maintenance"
            labelText="Maintenance"
            size="sm"
            value={maintenance === undefined ? 'all' : String(maintenance)}
            onChange={(e) => setParam('maintenance', e.target.value === 'all' ? null : e.target.value)}
          >
            {MAINTENANCE.map((m) => (
              <SelectItem key={m.value} value={m.value} text={m.label} />
            ))}
          </Select>
        </ResponsiveFilters>

        {openFirst ? (
          <>
            <Section id="open" title="Open">
              <IncidentList
                query={primary}
                items={primaryItems}
                filters={base}
                label="Open incidents"
                what="open incidents"
                now={now}
                showState={false}
                empty={
                  <EmptyState title={narrowed ? 'No open incidents match these filters' : 'No open incidents'}>
                    {narrowed ? matchHint : WHAT_OPENS}
                  </EmptyState>
                }
              />
            </Section>
            {/* Asked for at the same time, shown once the open ones are there, so it does not jump down when they come. */}
            {primary.isPending ? null : (
              <Section id="resolved" title="Resolved" description="Kept for incidents.retentionDays after they resolve.">
                <IncidentList
                  query={resolved}
                  items={resolvedItems}
                  filters={base}
                  label="Resolved incidents"
                  what="resolved incidents"
                  now={now}
                  showState={false}
                  empty={
                    <EmptyState title={narrowed ? 'No resolved incidents match these filters' : 'No resolved incidents'}>
                      {narrowed ? matchHint : 'Incidents move here once their signals have been quiet for incidents.resolveAfterMinutes.'}
                    </EmptyState>
                  }
                />
              </Section>
            )}
          </>
        ) : (
          <IncidentList
            query={primary}
            items={primaryItems}
            filters={{ ...base, state }}
            label="Incidents"
            what="incidents"
            now={now}
            showState={state === 'all'}
            empty={
              <EmptyState title="No incidents match these filters">
                {narrowed || state !== 'all' ? matchHint : WHAT_OPENS}
              </EmptyState>
            }
          />
        )}
      </Column>
    </Grid>
  );
}
