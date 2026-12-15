import { Button, Column, Grid, Link, SkeletonPlaceholder, Tile } from '@carbon/react';
import { ArrowRight } from '@carbon/icons-react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import { useOverview } from '../../api/hooks';
import type { Overview, SeverityCounts } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { Loading, NotReported } from '../../components/data/states';
import { Timestamp } from '../../components/data/Timestamp';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { SEVERITIES } from '../../components/status/severity';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader } from '../../components/shell/PageHeader';
import { assessmentHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { assessmentState } from '../readiness/assessmentState';

interface OverviewTileProps {
  label: string;
  value: ReactNode;
  children?: ReactNode;
  link?: { to: string; label: string };
}

/** Overview tile (docs/specs/ui-design.md, "Layout"): Carbon Tile on $layer-01, no border. */
function OverviewTile({ label, value, children, link }: OverviewTileProps) {
  const id = `kp-tile-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
  return (
    <Tile className="kp-tile" role="group" aria-labelledby={id}>
      <h2 id={id} className="kp-tile__label">
        {label}
      </h2>
      <div className="kp-tile__value">{value}</div>
      {children ? <div className="kp-tile__meta">{children}</div> : null}
      {link ? (
        <Link as={RouterLink} to={link.to} className="kp-tile__link" renderIcon={ArrowRight}>
          {link.label}
        </Link>
      ) : null}
    </Tile>
  );
}

function totalFindings(counts: SeverityCounts): number {
  return SEVERITIES.reduce((sum, severity) => sum + counts[severity], 0);
}

function SeverityBreakdown({ counts }: { counts: SeverityCounts }) {
  return (
    <ul className="kp-severity-list" aria-label="By severity">
      {SEVERITIES.map((severity) => (
        <li key={severity}>
          <SeverityLabel severity={severity}>{`${counts[severity]} ${severity}`}</SeverityLabel>
        </li>
      ))}
    </ul>
  );
}

function Tiles({ data, now }: { data: Overview; now: number }) {
  const { cluster, agents, findings, rollouts, last_assessment: last } = data;
  const notReady = cluster.nodes - cluster.nodes_ready;
  const open = totalFindings(findings);
  const lastState = last ? assessmentState(last.phase) : null;

  const tiles: ReactNode[] = [
    <OverviewTile key="version" label="Kubernetes version" value={cluster.version ?? <NotReported />}>
      API server version, from core's cluster cache.
    </OverviewTile>,
    <OverviewTile
      key="nodes"
      label="Nodes ready"
      value={`${cluster.nodes_ready} / ${cluster.nodes}`}
      link={{ to: '/nodes', label: 'View nodes' }}
    >
      {cluster.nodes === 0 ? (
        <StateLabel state="unknown" label="No nodes in the cache yet" />
      ) : notReady > 0 ? (
        <StateLabel state="failed" label={`${notReady} not ready`} />
      ) : (
        <StateLabel state="ok" label="All ready" />
      )}
    </OverviewTile>,
    <OverviewTile key="agents" label="Node agents" value={`${agents.reporting} reporting`} link={{ to: '/nodes', label: 'View agents' }}>
      <ul className="kp-state-list">
        <li>
          {agents.silent > 0 ? (
            <StateLabel state="investigate" label={`${agents.silent} silent`} />
          ) : (
            <StateLabel state="ok" label="0 silent" />
          )}
        </li>
        <li>
          {agents.missing > 0 ? (
            <StateLabel state="unknown" label={`${agents.missing} missing (no heartbeat Lease)`} />
          ) : (
            <StateLabel state="ok" label="0 missing" />
          )}
        </li>
      </ul>
    </OverviewTile>,
    <OverviewTile
      key="findings"
      label="Open findings"
      value={open}
      link={{ to: '/readiness', label: 'View in Upgrade readiness' }}
    >
      <SeverityBreakdown counts={findings} />
    </OverviewTile>,
    <OverviewTile key="rollouts" label="Active rollouts" value={rollouts.active}>
      {rollouts.active === 0 ? 'No upgrade rollout is being watched.' : 'Rollout monitors are watching an upgrade.'}
    </OverviewTile>,
    <OverviewTile
      key="last"
      label="Last assessment"
      value={last ? `Target ${last.target_version}` : 'None yet'}
      link={
        last
          ? { to: assessmentHref(last.id), label: 'Open assessment' }
          : { to: '/readiness', label: 'Go to Upgrade readiness' }
      }
    >
      {last && lastState ? (
        <>
          <StateLabel state={lastState.state} label={lastState.label} />{' '}
          {last.completed_at ? (
            <span className="kp-muted">
              <Timestamp iso={last.completed_at} relativeTo={now} />
            </span>
          ) : null}
          {last.summary ? <SeverityBreakdown counts={last.summary} /> : null}
        </>
      ) : (
        'No upgrade assessment has run on this cluster.'
      )}
    </OverviewTile>,
    <OverviewTile key="incidents" label="Open incidents" value={<NotReported>Not available yet</NotReported>}>
      Incident tracking is not available in this release of core.
    </OverviewTile>,
  ];

  return (
    <Grid narrow className="kp-tiles">
      {tiles.map((tile, i) => (
        <Column key={i} sm={4} md={4} lg={4} className="kp-tiles__cell">
          {tile}
        </Column>
      ))}
    </Grid>
  );
}

/** Route `/`: the cluster at a glance. */
export function OverviewView() {
  const query = useOverview();
  const now = useNow(10_000);

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Cluster overview"
          description="Cluster health, findings and node agents at a glance. Updates live."
          actions={
            <Button as={RouterLink} to="/readiness" kind="primary" size="md">
              Run assessment
            </Button>
          }
        />
        <DataNotices query={query} what="the cluster overview" />
      </Column>
      <Column sm={4} md={8} lg={16}>
        {query.isPending ? (
          <Loading what="the cluster overview">
            <Grid narrow className="kp-tiles">
              {Array.from({ length: 4 }, (_, i) => (
                <Column key={i} sm={4} md={4} lg={4} className="kp-tiles__cell">
                  <SkeletonPlaceholder className="kp-tile-skeleton" />
                </Column>
              ))}
            </Grid>
          </Loading>
        ) : query.data ? (
          <Tiles data={query.data} now={now} />
        ) : null}
      </Column>
    </Grid>
  );
}
