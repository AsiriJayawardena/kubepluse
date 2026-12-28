import { Button, Link } from '@carbon/react';
import { useMemo, useState } from 'react';
import { Link as RouterLink } from 'react-router';

import { useEvents, type EventFilters } from '../../api/hooks/events';
import type { KubeEvent } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable } from '../../components/data/KpTable';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { ClampedText, EmptyValue, Mono, Num } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { StateLabel } from '../../components/status/StateLabel';
import { aboutWorkload, eventObjectHref, eventObjectLabel, warningsFirst, type WorkloadTarget } from './eventModel';

/** Rows shown before "Show all events". */
export const RECENT_EVENTS_SHOWN = 8;
/** Per request, when filtering a workload's events client-side. */
const WORKLOAD_PAGE = 100;

export type EventsTarget = { object: string } | { workload: WorkloadTarget };

function TypeCell({ type }: { type: string }) {
  return type === 'Warning' ? <StateLabel state="investigate" label="Warning" /> : <StateLabel state="ok" label={type || 'Normal'} />;
}

/**
 * "Recent events" for one node or workload (docs/specs/ui-design.md, "Kubernetes Events"): Warning
 * rows first, then Normal, up to RECENT_EVENTS_SHOWN, and "Show all events" for the rest.
 *
 * A node asks for its own key. A workload asks for its namespace's events and keeps those about it
 * and about pods whose names begin with its own (an API gap: no owner relation, no name prefix).
 */
export function RecentEvents({ target, now, what }: { target: EventsTarget; now: number; what: string }) {
  const [all, setAll] = useState(false);
  const workload = 'workload' in target ? target.workload : null;
  const base: EventFilters = workload ? { namespace: workload.namespace } : { object: 'object' in target ? target.object : '' };
  const pageSize = workload ? WORKLOAD_PAGE : RECENT_EVENTS_SHOWN * 4;
  const warnings = useEvents({ ...base, type: 'Warning' }, { pageSize });
  const normals = useEvents({ ...base, type: 'Normal' }, { pageSize });

  const rows = useMemo(() => {
    const loaded = [...(warnings.data?.pages ?? []), ...(normals.data?.pages ?? [])].flatMap((p) => p.items);
    return warningsFirst(workload ? loaded.filter((e) => aboutWorkload(e, workload)) : loaded);
  }, [warnings.data, normals.data, workload]);
  const shown = all ? rows : rows.slice(0, RECENT_EVENTS_SHOWN);
  const more = Boolean(warnings.hasNextPage || normals.hasNextPage);
  const pending = warnings.isPending || normals.isPending;
  // One failed half still shows the other's rows, with the stale or error notice of the failed one.
  const failed = warnings.isError ? warnings : normals.isError ? normals : null;

  async function showAll() {
    setAll(true);
    const next = [warnings.hasNextPage ? warnings.fetchNextPage() : null, normals.hasNextPage ? normals.fetchNextPage() : null];
    await Promise.all(next);
  }

  return (
    <>
      {workload ? (
        <p className="kp-muted">
          Events about this workload, and about its pods, ReplicaSets and Jobs. Core records no owner for an Event, so the pods it
          lists are matched exactly and replaced ones by their names, which begin with <Mono>{`${workload.name}-`}</Mono>.
        </p>
      ) : null}
      <DataNotices query={failed ?? (warnings.data ? warnings : normals)} what={what} />
      <Loads pending={pending} skeleton={<TableLoading what={what} columns={['Type', 'Reason', 'Message', 'Count', 'Last seen']} rows={3} />}>
        {warnings.data || normals.data ? (
          <>
            <KpTable<KubeEvent>
              label={`Recent events: ${what}`}
              cardsBelowMd
              live={{ noun: 'event', view: `${all} ${viewOf(warnings)} ${viewOf(normals)}` }}
              rows={shown}
              rowKey={(e) => e.id}
              columns={[
                { key: 'type', header: 'Type', render: (e) => <TypeCell type={e.type} /> },
                { key: 'reason', header: 'Reason', render: (e) => e.reason },
                ...(workload
                  ? [
                      {
                        key: 'object',
                        header: 'Object',
                        render: (e: KubeEvent) => {
                          const href = eventObjectHref(e.regarding);
                          return href ? (
                            <Link as={RouterLink} to={href}>
                              {eventObjectLabel(e.regarding)}
                            </Link>
                          ) : (
                            <Mono>{eventObjectLabel(e.regarding)}</Mono>
                          );
                        },
                      },
                    ]
                  : []),
                { key: 'note', header: 'Message', render: (e) => (e.note ? <ClampedText text={e.note} /> : <EmptyValue label="No message" />) },
                { key: 'count', header: 'Count', render: (e) => <Num value={e.count} /> },
                { key: 'ts', header: 'Last seen', render: (e) => <Timestamp iso={e.ts} relativeTo={now} /> },
                {
                  key: 'controller',
                  header: 'Reported by',
                  render: (e) => (e.reporting_controller ? <code className="kp-code">{e.reporting_controller}</code> : <EmptyValue label="Not reported" />),
                },
              ]}
              empty={
                <EmptyState title="No events stored">
                  KubePulse has no Kubernetes Event for {workload ? 'this workload' : 'this node'}. Events are kept for the retention period
                  (collection.events.retentionDays).
                </EmptyState>
              }
            />
            {!all && (rows.length > RECENT_EVENTS_SHOWN || more) ? (
              <Button kind="tertiary" size="sm" onClick={() => void showAll()}>
                Show all events
              </Button>
            ) : null}
            {all && more ? (
              <Button
                kind="tertiary"
                size="sm"
                onClick={() => void showAll()}
                disabled={warnings.isFetchingNextPage || normals.isFetchingNextPage}
              >
                {warnings.isFetchingNextPage || normals.isFetchingNextPage ? 'Loading…' : 'Load more events'}
              </Button>
            ) : null}
          </>
        ) : null}
      </Loads>
    </>
  );
}
