import { Link } from '@carbon/react';
import { useMemo } from 'react';
import { Link as RouterLink } from 'react-router';

import { useIncidents } from '../../api/hooks/incidents';
import { DataNotices } from '../../components/data/DataNotices';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { incidentsHref } from '../../lib/links';
import { IncidentsTable } from './IncidentsTable';

/** How many of a node's open incidents the node page lists; the rest are a link away. */
const SHOWN = 10;

/**
 * A node's own open incidents (`GET /incidents?state=open&entity=/Node//<name>`), for the node
 * page. Workload incidents whose pods ran on the node are on the Incidents page: core filters by
 * the incident's entity only.
 */
export function NodeIncidents({ node, now }: { node: string; now: number }) {
  const entity = `/Node//${node}`;
  const query = useIncidents({ state: 'open', entity_kind: 'node', entity }, { pageSize: SHOWN });
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);

  return (
    <>
      <DataNotices query={query} what="this node's incidents" />
      <Loads pending={query.isPending} skeleton={<TableLoading what="this node's incidents" columns={['Severity', 'Incident', 'Likely cause', 'Opened']} rows={1} />}>
        {query.data ? (
          <>
            <IncidentsTable
              label={`Open incidents on ${node}`}
              incidents={items}
              now={now}
              hideEntity
              empty={<EmptyState title="No open incidents">KubePulse has no open incident on this node.</EmptyState>}
            />
            {query.hasNextPage ? (
              <Link as={RouterLink} to={incidentsHref({ state: 'open', entity_kind: 'node' })}>
                View every open node incident
              </Link>
            ) : null}
          </>
        ) : null}
      </Loads>
    </>
  );
}
