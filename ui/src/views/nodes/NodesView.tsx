import { Column, Grid, Link } from '@carbon/react';
import { useMemo } from 'react';
import { Link as RouterLink } from 'react-router';

import { RiskLabel } from '../../components/status/RiskLabel';
import { useNodes } from '../../api/hooks';
import type { Node } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable, type Column as TableColumn } from '../../components/data/KpTable';
import { EmptyState, Loads, NotReported, TableLoading } from '../../components/data/states';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader } from '../../components/shell/PageHeader';
import { nodeHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { AgentCell, ProbeSummary, UpgradeWindowSummary } from './NodeCells';
import { readReport, readyState } from './nodeModel';

const AGENT_ORDER = { silent: 0, missing: 1, reporting: 2 } as const;

function columns(fetchedAt: number, now: number): TableColumn<Node>[] {
  return [
    {
      key: 'name',
      header: 'Name',
      sortValue: (n) => n.name,
      sortLabels: ['A to Z', 'Z to A'],
      render: (n) => (
        <Link as={RouterLink} to={nodeHref(n.name)} className="kp-node-name">
          {n.name}
        </Link>
      ),
    },
    {
      key: 'roles',
      header: 'Roles',
      sortValue: (n) => n.roles.join(','),
      render: (n) => (n.roles.length > 0 ? n.roles.join(', ') : <span className="kp-muted">No role label</span>),
    },
    {
      key: 'kubelet',
      header: 'Kubelet',
      sortValue: (n) => n.kubelet_version ?? null,
      render: (n) => (n.kubelet_version ? <code className="kp-code">{n.kubelet_version}</code> : <NotReported />),
    },
    {
      key: 'ready',
      header: 'Ready',
      sortValue: (n) => (n.ready === true ? 2 : n.ready === false ? 0 : 1),
      render: (n) => <StateLabel {...readyState(n.ready)} />,
    },
    {
      key: 'cordoned',
      header: 'Scheduling',
      sortValue: (n) => (n.unschedulable ? 0 : 1),
      render: (n) =>
        n.unschedulable ? <StateLabel state="investigate" label="Cordoned" /> : <span>Schedulable</span>,
    },
    {
      key: 'agent',
      header: 'Agent',
      sortValue: (n) => AGENT_ORDER[n.agent.state],
      render: (n) => <AgentCell agent={n.agent} fetchedAt={fetchedAt} now={now} />,
    },
    {
      key: 'probes',
      header: 'Probe health',
      render: (n) => <ProbeSummary report={readReport(n.report)} />,
    },
    {
      key: 'window',
      header: 'Upgrade window',
      sortValue: (n) => (readReport(n.report)?.upgradeWindow?.active ? 0 : 1),
      render: (n) => <UpgradeWindowSummary window={readReport(n.report)?.upgradeWindow ?? null} now={now} />,
    },
    {
      key: 'detections',
      header: 'Detections (24 h)',
      sortValue: (n) => n.detections_24h?.max_risk ?? -1,
      render: (n) => {
        const summary = n.detections_24h;
        if (!summary) return <NotReported />;
        // A count of zero is data, so it shows as 0 (as Open findings does), not as a word.
        if (summary.count === 0 || summary.max_risk == null) return <span className="kp-num kp-muted">0</span>;
        return (
          <span className="kp-cell-stack">
            <Link as={RouterLink} to={nodeHref(n.name, 'detections')}>
              {summary.count}
            </Link>
            <RiskLabel risk={summary.max_risk} />
          </span>
        );
      },
    },
    {
      key: 'findings',
      header: 'Open findings',
      sortValue: (n) => -n.open_findings,
      render: (n) =>
        n.open_findings > 0 ? (
          <Link as={RouterLink} to={nodeHref(n.name, 'findings')}>
            {n.open_findings}
          </Link>
        ) : (
          <span className="kp-num">0</span>
        ),
    },
  ];
}

const COLUMN_HEADERS = ['Name', 'Roles', 'Kubelet', 'Ready', 'Scheduling', 'Agent', 'Probe health', 'Upgrade window', 'Detections (24 h)', 'Open findings'];

/** Route `/nodes`: every node with readiness, its agent's heartbeat, probes and upgrade window. */
export function NodesView() {
  const query = useNodes();
  const now = useNow(5_000);
  const cols = useMemo(() => columns(query.dataUpdatedAt, now), [query.dataUpdatedAt, now]);
  const nodes = query.data?.items ?? [];

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Nodes"
          description="Every node with its readiness, its KubePulse agent's heartbeat, probe results and upgrade window. Updates live."
        />
        <DataNotices query={query} what="the node list" />
        <Loads pending={query.isPending} skeleton={<TableLoading what="nodes" columns={COLUMN_HEADERS} rows={3} />}>
          {query.data ? (
            <KpTable
              label="Nodes"
              columns={cols}
              rows={nodes}
              rowKey={(n) => n.name}
              initialSort={{ key: 'name', direction: 'ASC' }}
              cardsBelowLg
              live={{ noun: 'node' }}
              empty={<EmptyState title="No nodes yet">Core's cluster cache has no Node objects.</EmptyState>}
            />
          ) : null}
        </Loads>
      </Column>
    </Grid>
  );
}
