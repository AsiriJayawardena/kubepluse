import { memo } from 'react';
import { Button, Column, Grid, Link, SkeletonPlaceholder, Tile } from '@carbon/react';
import { ArrowRight } from '@carbon/icons-react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import { useOverview } from '../../api/hooks';
import { useDetectionFeed } from '../../api/hooks/detections';
import { useActiveRollout } from '../../api/hooks/rollouts';
import { useSeriesFeatures } from '../../api/hooks/series';
import type { Overview, SeverityCounts } from '../../api/types';
import { ClusterSeriesChart } from '../../components/charts/SeriesCharts';
import { TimeWindowPicker } from '../../components/charts/TimeWindowPicker';
import { useTimeWindow } from '../../components/charts/useTimeWindow';
import { Section } from '../../components/data/Section';
import { DataNotices } from '../../components/data/DataNotices';
import { Loading, Loads, NotReported } from '../../components/data/states';
import { Timestamp } from '../../components/data/Timestamp';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { SEVERITIES } from '../../components/status/severity';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader } from '../../components/shell/PageHeader';
import { assessmentHref, incidentsHref, rolloutHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { LiveValue } from '../../motion/LiveValue';
import { assessmentState } from '../readiness/assessmentState';
import { RecommendationLabel } from '../rollouts/RolloutLabels';
import { versionsText } from '../rollouts/rolloutModel';
import { metricsStoreView } from './overviewModel';

interface OverviewTileProps {
  label: string;
  value: ReactNode;
  children?: ReactNode;
  link?: { to: string; label: string };
}

/**
 * Overview tile (docs/specs/ui-design.md, "Layout"): Carbon Tile on $layer-01, no border. A title,
 * one number, a line or two of context and a link.
 */
function OverviewTile({ label, value, children, link }: OverviewTileProps) {
  const id = `kp-tile-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
  return (
    <Tile className="kp-tile" role="group" aria-labelledby={id}>
      <h3 id={id} className="kp-tile__label">
        {label}
      </h3>
      <div className="kp-tile__value">{typeof value === 'object' ? value : <LiveValue value={String(value)}>{value}</LiveValue>}</div>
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

function SeverityBreakdown({ counts, inline = false }: { counts: SeverityCounts; inline?: boolean }) {
  return (
    <ul className={inline ? 'kp-severity-list kp-severity-list--inline' : 'kp-severity-list'} aria-label="By severity">
      {SEVERITIES.map((severity) => (
        <li key={severity} className={counts[severity] === 0 ? 'kp-severity-list__zero' : undefined}>
          <SeverityLabel severity={severity}>{`${counts[severity]} ${severity}`}</SeverityLabel>
        </li>
      ))}
    </ul>
  );
}

/**
 * Tiles on Carbon's grid: one column on small screens, two on medium, four on large. A nested
 * Grid is a subgrid; the default (wide) mode keeps tile edges in line with the headings above
 * them (a `narrow` subgrid hangs 16 px to the left).
 */
function TileGrid({ children }: { children: ReactNode }) {
  return (
    <Grid className="kp-tiles">
      {children}
    </Grid>
  );
}

function Cell({ children, wide = false }: { children: ReactNode; wide?: boolean }) {
  return (
    <Column sm={4} md={wide ? 8 : 4} lg={wide ? 8 : 4} className="kp-tiles__cell">
      {children}
    </Column>
  );
}

function MetricsStoreTile() {
  const features = useSeriesFeatures();
  const view = metricsStoreView(features.data, features.error);
  return (
    <OverviewTile label="Metrics store" value={view.value ?? <NotReported>Not reported yet</NotReported>}>
      <StateLabel state={view.state} label={view.label} />
      <p className="kp-tile__note">{view.detail}</p>
    </OverviewTile>
  );
}

/** Health first: nodes, agents, the metrics store, detections, then findings, incidents and rollouts. */
function HealthTiles({ data }: { data: Overview }) {
  const { cluster, agents, findings, rollouts, detections } = data;
  const notReady = cluster.nodes - cluster.nodes_ready;
  const open = totalFindings(findings);

  return (
    <TileGrid>
      <Cell>
        <OverviewTile label="Nodes ready" value={`${cluster.nodes_ready} / ${cluster.nodes}`} link={{ to: '/nodes', label: 'View nodes' }}>
          {cluster.nodes === 0 ? (
            <StateLabel state="unknown" label="No nodes in the cache yet" />
          ) : notReady > 0 ? (
            <StateLabel state="failed" label={`${notReady} not ready`} />
          ) : (
            <StateLabel state="ok" label="All ready" />
          )}
        </OverviewTile>
      </Cell>
      <Cell>
        <OverviewTile label="Node agents" value={`${agents.reporting} reporting`} link={{ to: '/nodes', label: 'View agents' }}>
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
        </OverviewTile>
      </Cell>
      <Cell>
        <MetricsStoreTile />
      </Cell>
      <Cell>
        <OverviewTile
          label="Detections (24 h)"
          value={detections ? detections.last_24h : <NotReported>Not available yet</NotReported>}
          link={{ to: '/detections?min_risk=0.6', label: 'View detections' }}
        >
          {detections ? (
            <ul className="kp-state-list">
              <li>
                {detections.investigate > 0 ? (
                  <StateLabel state="investigate" label={`${detections.investigate} to investigate`} />
                ) : (
                  <StateLabel state="ok" label="0 to investigate" />
                )}
              </li>
              <li>
                {detections.pause > 0 ? (
                  <StateLabel state="pause" label={`${detections.pause} high`} />
                ) : (
                  <StateLabel state="ok" label="0 high" />
                )}
              </li>
            </ul>
          ) : (
            'This core does not report detections.'
          )}
        </OverviewTile>
      </Cell>
      <Cell wide>
        <OverviewTile label="Open findings" value={open} link={{ to: '/readiness', label: 'View in Upgrade readiness' }}>
          <SeverityBreakdown counts={findings} inline />
        </OverviewTile>
      </Cell>
      <Cell>
        <IncidentsTile counts={data.incidents} />
      </Cell>
      <Cell>
        <RolloutsTile active={rollouts.active} />
      </Cell>
    </TileGrid>
  );
}

/**
 * Open incidents and how many of them are critical, each linked to the filtered incidents list
 * (filters live in its URL).
 */
function IncidentsTile({ counts }: { counts: Overview['incidents'] }) {
  const { open, critical } = counts;
  return (
    <OverviewTile label="Open incidents" value={open} link={{ to: incidentsHref({ state: 'open' }), label: 'View open incidents' }}>
      {open === 0 ? (
        <StateLabel state="ok" label="No open incidents" />
      ) : critical > 0 ? (
        <span className="kp-cell-stack">
          <SeverityLabel severity="critical">{`${critical} critical`}</SeverityLabel>
          <Link as={RouterLink} to={incidentsHref({ state: 'open', severity: 'critical' })}>
            View critical incidents
          </Link>
        </span>
      ) : (
        <StateLabel state="investigate" label="None critical" />
      )}
    </OverviewTile>
  );
}

/**
 * Rollouts: the count, and for the watched rollout its versions and recommendation, with a link
 * to its monitor ("Not evaluated" before its first scored window).
 */
function RolloutsTile({ active }: { active: number }) {
  const query = useActiveRollout(active > 0);
  const rollout = active > 0 ? (query.data ?? null) : null;
  return (
    <OverviewTile
      label="Active rollouts"
      value={active}
      link={rollout ? { to: rolloutHref(rollout.id), label: 'Open rollout monitor' } : { to: '/rollouts', label: 'View rollouts' }}
    >
      {active === 0 ? (
        'No upgrade rollout is being watched.'
      ) : rollout ? (
        <span className="kp-cell-stack">
          <span>{`Rollout ${versionsText(rollout)}`}</span>
          <RecommendationLabel recommendation={rollout.recommendation} />
        </span>
      ) : (
        'A rollout monitor is watching an upgrade.'
      )}
    </OverviewTile>
  );
}

/** The upgrade context: the version the cluster runs and the last readiness assessment. */
function UpgradeTiles({ data, now }: { data: Overview; now: number }) {
  const { cluster, last_assessment: last } = data;
  const lastState = last ? assessmentState(last.phase) : null;
  return (
    <TileGrid>
      <Cell>
        <OverviewTile
          label="Kubernetes version"
          value={cluster.version ?? <NotReported />}
          link={{ to: '/readiness', label: 'Check upgrade readiness' }}
        >
          API server version, from core&apos;s cluster cache.
        </OverviewTile>
      </Cell>
      <Column sm={4} md={4} lg={12} className="kp-tiles__cell">
        <OverviewTile
          label="Last assessment"
          value={last ? `Target ${last.target_version}` : 'None yet'}
          link={
            last ? { to: assessmentHref(last.id), label: 'Open assessment' } : { to: '/readiness', label: 'Go to Upgrade readiness' }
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
              {last.summary ? <SeverityBreakdown counts={last.summary} inline /> : null}
            </>
          ) : (
            'No upgrade assessment has run on this cluster.'
          )}
        </OverviewTile>
      </Column>
    </TileGrid>
  );
}

const RATIO_DOMAIN = [0, 1] as const;

/** Probe health and node load across the cluster. One time window for the section. */
// memo: the page clock (useNow) re-renders its parent every few seconds; the charts must not follow.
const ClusterMetrics = memo(function ClusterMetrics() {
  const [window, setWindow] = useTimeWindow();
  // One feed for the three charts; the reference is stable while the data is unchanged.
  const feed = useDetectionFeed(Math.max(1, Math.ceil(window.seconds / 3_600)));
  const detections = feed.data ?? null;
  return (
    <Section
      id="metrics"
      title="Cluster metrics"
      description="Pod-to-pod probe success and node load from the metrics store. Charts refresh on their own."
    >
      <div className="kp-chart-toolbar">
        <TimeWindowPicker value={window} onChange={setWindow} />
      </div>
      <div className="kp-chart-grid">
        <ClusterSeriesChart
          feature="probe_success:cross_node_pod"
          window={window}
          title="Pod-to-pod probe success"
          description="Share of successful cross-node pod probes, by node."
          domain={RATIO_DOMAIN}
          order="lowest-first"
          detections={detections}
        />
        <ClusterSeriesChart feature="node_cpu" window={window} title="Node CPU" description="Cores in use, by node." order="highest-first" detections={detections} />
        <ClusterSeriesChart
          feature="node_memory"
          window={window}
          title="Node memory"
          description="Working set, by node."
          order="highest-first"
          detections={detections}
        />
      </div>
    </Section>
  );
});

function TilesLoading() {
  return (
    <Loading what="the cluster overview">
      <TileGrid>
        {[false, false, false, false, true, false, false].map((wide, i) => (
          <Cell key={i} wide={wide}>
            <SkeletonPlaceholder className="kp-tile-skeleton" />
          </Cell>
        ))}
      </TileGrid>
    </Loading>
  );
}

/**
 * Route `/`: the cluster at a glance, most urgent first (docs/specs/ui-design.md, "Overview"):
 * health (nodes, agents, metrics store, detections, findings, incidents, rollouts), then the
 * metric charts, then the upgrade context (version and last assessment).
 */
export function OverviewView() {
  const query = useOverview();
  const now = useNow(10_000);

  return (
    <Grid className="kp-in-order">
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Cluster overview"
          description="Cluster health, detections and findings at a glance, most urgent first. Updates live."
          actions={
            <Button as={RouterLink} to="/readiness" kind="primary" size="md">
              Run assessment
            </Button>
          }
        />
        <DataNotices query={query} what="the cluster overview" />
      </Column>
      <Column sm={4} md={8} lg={16}>
        <section aria-labelledby="kp-health-heading" className="kp-overview__group">
          <h2 id="kp-health-heading" className="kp-section__title">
            Health
          </h2>
          <Loads pending={query.isPending} skeleton={<TilesLoading />}>
            {query.data ? <HealthTiles data={query.data} /> : null}
          </Loads>
        </section>
      </Column>
      <Column sm={4} md={8} lg={16}>
        <ClusterMetrics />
      </Column>
      <Column sm={4} md={8} lg={16}>
        {query.data ? (
          <section aria-labelledby="kp-upgrade-heading" className="kp-section">
            <h2 id="kp-upgrade-heading" className="kp-section__title">
              Upgrade
            </h2>
            <UpgradeTiles data={query.data} now={now} />
          </section>
        ) : null}
      </Column>
    </Grid>
  );
}
