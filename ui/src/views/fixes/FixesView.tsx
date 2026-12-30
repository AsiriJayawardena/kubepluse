import { Button, Column, Grid, Link } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { useFixes, useFixPolicy } from '../../api/hooks/fixes';
import type { FixState, FixSummary } from '../../api/types';
import { AdviceNote } from '../../components/data/AdviceNote';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable, type Column as TableColumn } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { EmptyValue } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { PageHeader } from '../../components/shell/PageHeader';
import { StateLabel } from '../../components/status/StateLabel';
import { findingHref, fixHref, incidentHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { fixObject, fixTitle, needsLook, stateView, waitsForPerson } from './fixModel';
import './fixes.scss';

const OPEN: readonly FixState[] = [
  'undo_failed',
  'partly_works',
  'awaiting_approval',
  'planning',
  'choosing',
  'checking',
  'applying',
  'verifying',
  'undoing',
];
const ENDED: readonly FixState[] = ['undo_failed', 'fixed', 'undone', 'superseded', 'no_action', 'refused', 'rejected', 'expired', 'failed'];

function columns(now: number): readonly TableColumn<FixSummary>[] {
  return [
    {
      key: 'fix',
      header: 'Fix',
      render: (f) => (
        <Link as={RouterLink} to={fixHref(f.id)}>
          {fixTitle(f)}
        </Link>
      ),
    },
    { key: 'state', header: 'State', sortValue: (f) => stateView(f).label, render: (f) => <StateLabel {...stateView(f)} /> },
    { key: 'object', header: 'Object', sortValue: fixObject, render: (f) => fixObject(f) ?? <EmptyValue label="Not one object" /> },
    {
      key: 'for',
      header: 'For',
      render: (f) => (
        <Link as={RouterLink} to={f.trigger.type === 'incident' ? incidentHref(f.trigger.id) : findingHref(f.trigger.id)}>
          {f.trigger.type === 'incident' ? 'Incident' : 'Finding'}
        </Link>
      ),
    },
    {
      key: 'asked',
      header: 'Asked',
      sortValue: (f) => f.created_at,
      sortLabels: ['oldest first', 'newest first'],
      render: (f) => <Timestamp iso={f.created_at} relativeTo={now} />,
    },
  ];
}

function Fixes({ label, rows, now, empty, view }: { label: string; rows: readonly FixSummary[]; now: number; empty: string; view?: string }) {
  return (
    <KpTable<FixSummary>
      label={label}
      rows={rows}
      rowKey={(f) => f.id}
      cardsBelowMd
      live={{ noun: 'fix', view }}
      columns={columns(now)}
      empty={<EmptyState title={empty} />}
    />
  );
}

/** Route `/fixes` (docs/specs/ui-design.md, "Fixes"): what waits for a person, what is on its way, and the history. */
export function FixesView() {
  const policy = useFixPolicy();
  const open = useFixes({ states: OPEN }, { pageSize: 100 });
  const ended = useFixes({ states: ENDED });
  const now = useNow(5_000);

  const openRows = open.data?.pages.flatMap((p) => p.items) ?? [];
  // A failed undo comes first.
  const waiting = openRows.filter(waitsForPerson).sort((a, b) => Number(needsLook(b)) - Number(needsLook(a)));
  const working = openRows.filter((f) => !waitsForPerson(f) && f.state !== 'undo_failed');
  const history = (ended.data?.pages.flatMap((p) => p.items) ?? []).filter((f) => !needsLook(f));
  const headers = columns(now).map((c) => c.header);

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Fixes"
          description="A fix changes one object after a person approved exactly that change. KubePulse then watches whether it works, and puts the old values back when it does not."
        />
        {policy.data && !policy.data.enabled ? (
          <AdviceNote lead="Approved fixes are off, which is the default.">
            KubePulse changes nothing in this cluster. An administrator can turn them on in the chart: remediation.fix.enabled, with the
            namespaces it may change. Earlier fixes stay readable here.
          </AdviceNote>
        ) : null}
        <DataNotices query={open} what="fixes" />
        <Loads pending={open.isPending} skeleton={<TableLoading what="fixes" columns={headers} />}>
          <Section id="waiting" title="Waiting for a person">
            <Fixes label="Fixes waiting for a person" rows={waiting} now={now} empty="Nothing waits for you" />
          </Section>
          {working.length > 0 ? (
            <Section id="working" title="In progress">
              <Fixes label="Fixes in progress" rows={working} now={now} empty="Nothing is in progress" />
            </Section>
          ) : null}
          <Section id="history" title="History" description="Kept for audit.retentionDays.">
            <Loads pending={ended.isPending} skeleton={<TableLoading what="earlier fixes" columns={headers} />}>
              <Fixes
                label="Earlier fixes"
                rows={history}
                now={now}
                view={viewOf(ended)}
                empty={policy.data?.enabled ? 'No fix has ended yet. Ask for one on an incident or a finding.' : 'No fix has been made here'}
              />
              {ended.hasNextPage ? (
                <Button kind="ghost" size="sm" disabled={ended.isFetchingNextPage} onClick={() => void ended.fetchNextPage()}>
                  Load older
                </Button>
              ) : null}
            </Loads>
          </Section>
        </Loads>
      </Column>
    </Grid>
  );
}
