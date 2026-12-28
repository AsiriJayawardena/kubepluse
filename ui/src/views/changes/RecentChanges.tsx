import { Checkbox } from '@carbon/react';
import { useId, useState } from 'react';

import { useObjectChanges } from '../../api/hooks';
import type { Change } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable } from '../../components/data/KpTable';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { ClampedText, EmptyValue } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { ChangeDetails } from '../timeline/ChangeDetails';

/** How far back "Recent changes" looks. */
export const RECENT_CHANGES_HOURS = 168;

/**
 * "Recent changes" for one object (docs/specs/ui-design.md, "Workload detail"): the change journal
 * filtered by namespace, kind and name, newest first, over the last 7 days. People and unknown
 * actors by default (`actor=user,unknown`); a checkbox adds the controllers' own changes. Each row
 * expands to the record's tool, fields and redacted diff.
 */
export function RecentChanges({ namespace, kind, name, now, what }: { namespace: string; kind: string; name: string; now: number; what: string }) {
  const [controllers, setControllers] = useState(false);
  const checkboxId = useId();
  const query = useObjectChanges({ namespace, kind, name, windowHours: RECENT_CHANGES_HOURS, actor: controllers ? 'all' : 'user,unknown' });
  const rows = query.data?.items ?? [];

  return (
    <>
      <DataNotices query={query} what={`${what}'s changes`} />
      <Checkbox id={checkboxId} labelText="Include changes made by controllers" checked={controllers} onChange={(_, { checked }) => setControllers(checked)} />
      <Loads pending={query.isPending} skeleton={<TableLoading what={`${what}'s changes`} columns={['When', 'Change', 'Tool', 'Actor']} rows={2} />}>
        {query.data ? (
          <>
            <KpTable<Change>
              label={`Recent changes: ${what}`}
              cardsBelowMd
              live={{ noun: 'change', view: viewOf(query, controllers) }}
              rows={rows}
              rowKey={(c) => c.id}
              columns={[
                { key: 'ts', header: 'When', render: (c) => <Timestamp iso={c.ts} relativeTo={now} />, sortValue: (c) => c.ts, sortLabels: ['oldest first', 'newest first'] },
                {
                  key: 'summary',
                  header: 'Change',
                  render: (c) => (c.summary.length > 0 ? <ClampedText text={c.summary.join('; ')} /> : <EmptyValue label="No summary" />),
                },
                { key: 'tool', header: 'Tool', render: (c) => (c.manager ? <code className="kp-code">{c.manager}</code> : <EmptyValue label="Not known" />), sortValue: (c) => c.manager },
                { key: 'actor', header: 'Actor', render: (c) => c.actor, sortValue: (c) => c.actor },
              ]}
              initialSort={{ key: 'ts', direction: 'DESC' }}
              renderExpanded={(c) => <ChangeDetails change={c} />}
              expandLabel={(c) => `Show the details and diff of the change at ${c.ts}`}
              empty={
                <EmptyState title="No recent changes">
                  {controllers
                    ? 'The change journal has no record for this object in the last 7 days.'
                    : 'No person or unknown tool changed this object in the last 7 days. Tick the box to include controllers.'}
                </EmptyState>
              }
            />
            {query.data.next_cursor ? <p className="kp-muted">Showing the newest {rows.length} changes. Older ones are on the timeline.</p> : null}
          </>
        ) : null}
      </Loads>
    </>
  );
}
