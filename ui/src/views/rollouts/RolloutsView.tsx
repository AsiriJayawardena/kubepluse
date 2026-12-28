import { Button, Column, Grid, InlineLoading, Link, Select, SelectItem, SkeletonPlaceholder } from '@carbon/react';
import { ArrowRight } from '@carbon/icons-react';
import { useId, useMemo, useState, type ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import { useActiveRollout, useRollouts, type RolloutPhaseFilter } from '../../api/hooks/rollouts';
import type { Rollout } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable } from '../../components/data/KpTable';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { Section } from '../../components/data/Section';
import { EmptyState, Loading, Loads, TableLoading } from '../../components/data/states';
import { EmptyValue, Mono, Num } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { PageHeader } from '../../components/shell/PageHeader';
import { rolloutHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { CohortProgress, PhaseLabel, RecommendationLabel, StepSummary } from './RolloutLabels';
import { ORIGIN_LABEL, ROLLOUT_KIND_LABEL, rolloutDuration, versionsText } from './rolloutModel';

const PHASES: readonly { value: RolloutPhaseFilter; label: string }[] = [
  { value: 'Completed,Aborted', label: 'Ended (completed or aborted)' },
  { value: 'all', label: 'All' },
  { value: 'Watching', label: 'Watching' },
  { value: 'Completed', label: 'Completed' },
  { value: 'Aborted', label: 'Aborted' },
];
const DEFAULT_PHASE: RolloutPhaseFilter = 'Completed,Aborted';

/** The watched rollout, on a $layer-01 panel: versions, recommendation, cohort progress, current step. */
function ActiveRolloutPanel({ rollout, now }: { rollout: Rollout; now: number }) {
  const headingId = useId();
  return (
    <div className="kp-rollout-panel" role="group" aria-labelledby={headingId}>
      <div className="kp-rollout-panel__head">
        <h3 id={headingId} className="kp-rollout-panel__title">
          {`Rollout ${versionsText(rollout)}`}
        </h3>
        <PhaseLabel rollout={rollout} />
      </div>
      <p className="kp-rollout-panel__meta">
        {ROLLOUT_KIND_LABEL[rollout.kind]} · {ORIGIN_LABEL[rollout.origin].toLowerCase()} · started{' '}
        <Timestamp iso={rollout.started_at} relativeTo={now} /> · running for {rolloutDuration(rollout, now) ?? 'an unknown time'}
      </p>
      <div className="kp-rollout-panel__grid">
        <div className="kp-rollout-panel__cell">
          <p className="kp-rollout-panel__label">Recommendation</p>
          <RecommendationLabel recommendation={rollout.recommendation} explain />
          {rollout.recommendation ? null : (
            <p className="kp-muted kp-rollout-panel__note">
              No window has been scored yet. Core tracks the rollout; it needs the metrics store to score it.
            </p>
          )}
        </div>
        <div className="kp-rollout-panel__cell">
          <CohortProgress cohorts={rollout.cohorts} />
        </div>
        <div className="kp-rollout-panel__cell">
          <p className="kp-rollout-panel__label">Current step</p>
          <StepSummary step={rollout.current_step} now={now} />
        </div>
      </div>
      <div className="kp-rollout-panel__actions">
        <Button as={RouterLink} to={rolloutHref(rollout.id)} kind="primary" size="md" renderIcon={ArrowRight}>
          Open rollout monitor
        </Button>
      </div>
    </div>
  );
}

/** Rollouts, newest first: versions, phase, recommendation, progress, current step and timing. */
function RolloutsTable({ rollouts, now, empty, view }: { rollouts: readonly Rollout[]; now: number; empty: ReactNode; view: string }) {
  return (
    <KpTable<Rollout>
      label="Rollouts"
      rows={rollouts}
      rowKey={(r) => r.id}
      initialSort={{ key: 'started', direction: 'DESC' }}
      cardsBelowMd
      cardTitleKey="rollout"
      live={{ noun: 'rollout', view }}
      columns={[
        {
          key: 'rollout',
          header: 'Rollout',
          sortValue: (r) => `${r.from_version} ${r.to_version}`,
          render: (r) => (
            <span className="kp-cell-stack">
              <Link as={RouterLink} to={rolloutHref(r.id)}>
                {versionsText(r)}
              </Link>
              {r.name ? <Mono className="kp-rollout-name">{r.name}</Mono> : <span className="kp-muted">No RolloutMonitor</span>}
            </span>
          ),
        },
        { key: 'phase', header: 'Phase', sortValue: (r) => r.phase, render: (r) => <PhaseLabel rollout={r} /> },
        {
          key: 'recommendation',
          header: 'Recommendation',
          sortValue: (r) => r.recommendation?.risk,
          sortLabels: ['lowest risk first', 'highest risk first'],
          render: (r) => <RecommendationLabel recommendation={r.recommendation} />,
        },
        {
          key: 'cohorts',
          header: 'Upgraded',
          sortValue: (r) => r.cohorts.upgraded / Math.max(1, r.cohorts.upgraded + r.cohorts.pending),
          render: (r) => <Num value={`${r.cohorts.upgraded} of ${r.cohorts.upgraded + r.cohorts.pending}`} />,
        },
        { key: 'step', header: 'Current step', render: (r) => <StepSummary step={r.current_step} now={now} /> },
        { key: 'kind', header: 'Kind', sortValue: (r) => r.kind, render: (r) => ROLLOUT_KIND_LABEL[r.kind] },
        {
          key: 'started',
          header: 'Started',
          sortValue: (r) => r.started_at,
          sortLabels: ['oldest first', 'newest first'],
          render: (r) => <Timestamp iso={r.started_at} relativeTo={now} />,
        },
        { key: 'duration', header: 'Duration', render: (r) => rolloutDuration(r, now) ?? <EmptyValue label="Unknown" /> },
      ]}
      empty={empty}
    />
  );
}

/** What the page says when core has no rollout at all: how one starts being watched. */
function NoRollouts() {
  return (
    <EmptyState title="No rollouts yet">
      KubePulse starts watching a rollout on its own when node kubelet versions begin to diverge or the control
      plane&apos;s static-pod images change to a new version (intelligence.runtime.autoDetect, on by default), and records
      it as a RolloutMonitor resource named after its versions. To watch a planned upgrade from its first step, create a
      RolloutMonitor yourself before you start, with the versions in spec.fromVersion and spec.toVersion. When upgraded
      nodes are not told apart by their kubelet version (a new node pool, an OS or image rollout), set
      spec.cohorts.upgradedSelector to a node label selector: nodes that match count as upgraded. KubePulse only
      advises: it never pauses or changes a rollout.
    </EmptyState>
  );
}

/**
 * Route `/rollouts`: the rollout core watches now, then every rollout with a phase filter (ended by
 * default) and cursor paging. Updates live from SSE `rollout.updated` and `recommendation.changed`.
 */
export function RolloutsView() {
  const [phase, setPhase] = useState<RolloutPhaseFilter>(DEFAULT_PHASE);
  const active = useActiveRollout();
  const list = useRollouts(phase);
  const now = useNow(10_000);
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const nothingAtAll = active.data === null && phase === DEFAULT_PHASE && list.data !== undefined && items.length === 0;

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Rollouts"
          description="Upgrade rollouts KubePulse watches, with its recommendation for each: continue, investigate or pause. KubePulse only advises; it never pauses a rollout. Updates live."
        />
        <Section id="watching" title="Watching now">
          <DataNotices query={active} what="the watched rollout" />
          <Loads
            pending={active.isPending}
            skeleton={
              <Loading what="the watched rollout">
                <SkeletonPlaceholder className="kp-rollout-panel__skeleton" />
              </Loading>
            }
          >
            {active.data ? (
              <ActiveRolloutPanel rollout={active.data} now={now} />
            ) : active.data === null && !nothingAtAll ? (
              <EmptyState title="No rollout is being watched">
                KubePulse starts watching when node versions begin to diverge. Past rollouts are listed below.
              </EmptyState>
            ) : null}
          </Loads>
          {nothingAtAll ? <NoRollouts /> : null}
        </Section>

        <Section id="rollouts" title="All rollouts" description="Newest first. Open one for its steps, cohort charts and detections.">
          <ResponsiveFilters label="Rollout filters" active={phase === DEFAULT_PHASE ? 0 : 1}>
            <Select
              id="kp-rollouts-phase"
              labelText="Phase"
              size="sm"
              value={phase}
              onChange={(e) => setPhase(e.target.value as RolloutPhaseFilter)}
            >
              {PHASES.map((p) => (
                <SelectItem key={p.value} value={p.value} text={p.label} />
              ))}
            </Select>
          </ResponsiveFilters>
          <DataNotices query={list} what="rollouts" />
          <Loads pending={list.isPending} skeleton={<TableLoading what="rollouts" columns={['Rollout', 'Phase', 'Recommendation', 'Upgraded', 'Current step', 'Started']} rows={3} />}>
            {list.data ? (
              <>
                <RolloutsTable
                  rollouts={items}
                  now={now}
                  view={viewOf(list, phase)}
                  empty={
                    <EmptyState title={phase === DEFAULT_PHASE ? 'No ended rollouts' : 'No rollouts match this filter'}>
                      {phase === DEFAULT_PHASE
                        ? 'Rollouts appear here once they complete or are aborted. Choose All to include the one being watched.'
                        : 'Choose another phase to see more.'}
                    </EmptyState>
                  }
                />
                {list.hasNextPage ? (
                  <Button kind="tertiary" size="md" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
                    {list.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load older rollouts'}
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
