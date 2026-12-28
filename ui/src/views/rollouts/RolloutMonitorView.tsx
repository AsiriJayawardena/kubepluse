import { Button, Column, Grid, InlineLoading, Select, SelectItem } from '@carbon/react';
import { useMemo, useState } from 'react';
import { useParams } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import {
  useDetectionsByIds,
  useRollout,
  useRolloutDetections,
  type RolloutDetectionFilters,
  type RolloutDetectionMode,
} from '../../api/hooks/rollouts';
import { useKnownRollout } from '../../api/hooks/known';
import type { RolloutDetail } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { Section } from '../../components/data/Section';
import { EmptyState, Loads, SummaryLoading, TableLoading } from '../../components/data/states';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { Banner, Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { formatRisk } from '../../lib/risk';
import { useNow } from '../../lib/useNow';
import { DetectionsTable } from '../detections/DetectionsTable';
import { CohortComparison } from './CohortComparison';
import { MAX_REASONS_SHOWN, RecommendationPanel } from './RecommendationPanel';
import { RiskHistory } from './RiskHistory';
import { CohortProgress, PhaseLabel } from './RolloutLabels';
import { clockTime, ORIGIN_LABEL, REASON_TEXT, ROLLOUT_KIND_LABEL, rolloutDuration, stepLabel, versionsText } from './rolloutModel';
import { StepTimeline } from './StepTimeline';

const CRUMBS = [{ label: 'Rollouts', to: '/rollouts' }] as const;

const MODES: readonly { value: '' | RolloutDetectionMode; label: string }[] = [
  { value: '', label: 'All modes' },
  { value: 'step', label: 'Step' },
  { value: 'cohort', label: 'Cohort' },
  { value: 'baseline', label: 'Baseline' },
];

/** Detections tied to this rollout, newest first, filtered by mode and step, with cursor paging. */
function RolloutDetections({ rollout, now }: { rollout: RolloutDetail; now: number }) {
  const [mode, setMode] = useState<'' | RolloutDetectionMode>('');
  const [stepId, setStepId] = useState('');
  const filters = useMemo<RolloutDetectionFilters>(() => ({ mode: mode || undefined, step_id: stepId || undefined }), [mode, stepId]);
  const query = useRolloutDetections(rollout.id, filters);
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);
  const narrowed = mode !== '' || stepId !== '';

  return (
    <>
      <ResponsiveFilters label="Detection filters" active={[mode !== '', stepId !== ''].filter(Boolean).length}>
        <Select id="kp-rollout-det-mode" labelText="Mode" size="sm" value={mode} onChange={(e) => setMode(e.target.value as '' | RolloutDetectionMode)}>
          {MODES.map((m) => (
            <SelectItem key={m.value || 'all'} value={m.value} text={m.label} />
          ))}
        </Select>
        <Select id="kp-rollout-det-step" labelText="Step" size="sm" value={stepId} onChange={(e) => setStepId(e.target.value)}>
          <SelectItem value="" text="All steps" />
          {rollout.context.steps.map((s) => (
            <SelectItem key={s.id} value={s.id} text={`${stepLabel(s)}, ${clockTime(s.ts_start)}`} />
          ))}
        </Select>
      </ResponsiveFilters>
      <DataNotices query={query} what="this rollout's detections" />
      <Loads pending={query.isPending} skeleton={<TableLoading what="this rollout's detections" columns={['Time', 'Entity', 'Detector', 'Mode', 'Risk', 'Explanation']} rows={3} />}>
        {query.data ? (
          <>
            <DetectionsTable
              label={`Detections for rollout ${versionsText(rollout)}`}
              detections={items}
              showEntity
              showMode
              now={now}
              view={viewOf(query, [mode, stepId])}
              empty={
                <EmptyState title={narrowed ? 'No detections match these filters' : 'No detections tied to this rollout'}>
                  {narrowed
                    ? 'Choose another mode or step to see more.'
                    : 'The detectors found nothing unusual on the upgraded nodes or around the rollout steps.'}
                </EmptyState>
              }
            />
            {query.hasNextPage ? (
              <Button kind="tertiary" size="md" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                {query.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load older detections'}
              </Button>
            ) : null}
          </>
        ) : null}
      </Loads>
    </>
  );
}

/** The banner's action: scroll to the recommendation and move focus to its heading. */
function showReasons() {
  const heading = document.getElementById('recommendation-heading');
  heading?.scrollIntoView?.({ block: 'start' });
  heading?.focus();
}

function RolloutBody({ rollout, now }: { rollout: RolloutDetail; now: number }) {
  const rec = rollout.recommendation ?? null;
  const reasonIds = useMemo(() => (rec ? rec.reasons.slice(0, MAX_REASONS_SHOWN) : []), [rec]);
  const reasons = useDetectionsByIds(reasonIds);
  const watching = rollout.phase === 'Watching';

  return (
    <>
      {watching && rec?.action === 'pause' ? (
        <Banner
          kind="error"
          title="Pause recommended"
          body={`Risk ${formatRisk(rec.risk)}${rec.hysteresis.since ? ` since ${clockTime(rec.hysteresis.since)}` : ''}. KubePulse never pauses a rollout itself: pause it with your upgrade tool, then look at the reasons.`}
          action={{ label: 'View the reasons', onClick: showReasons }}
        />
      ) : null}

      <Section id="summary" title="Summary">
        <KeyValueList
          items={[
            {
              label: 'Phase',
              value: (
                <span className="kp-cell-stack">
                  <PhaseLabel rollout={rollout} />
                  {rollout.reason ? <span className="kp-muted">{REASON_TEXT[rollout.reason]}</span> : null}
                </span>
              ),
            },
            { label: 'From version', value: rollout.from_version || null },
            { label: 'To version', value: rollout.to_version || <span className="kp-not-reported">Not known yet</span> },
            { label: 'Kind', value: ROLLOUT_KIND_LABEL[rollout.kind] },
            { label: 'Origin', value: ORIGIN_LABEL[rollout.origin] },
            {
              label: 'RolloutMonitor',
              value: rollout.name ? <Mono>{rollout.name}</Mono> : <span className="kp-muted">None: tracked without a RolloutMonitor</span>,
            },
            { label: 'Started', value: <Timestamp iso={rollout.started_at} /> },
            { label: 'Ended', value: rollout.ended_at ? <Timestamp iso={rollout.ended_at} /> : <span className="kp-muted">Still watching</span> },
            { label: watching ? 'Running for' : 'Duration', value: rolloutDuration(rollout, now) },
            { label: 'Cohorts', value: <CohortProgress cohorts={rollout.cohorts} /> },
            { label: 'Rollout id', value: <Mono>{rollout.id}</Mono> },
          ]}
        />
      </Section>

      <Section
        id="recommendation"
        title="Recommendation"
        focusableHeading
        description="What KubePulse advises for the next step, from the detections tied to this rollout. It never pauses or resumes anything itself."
      >
        <RecommendationPanel rollout={rollout} reasons={reasons} now={now} />
      </Section>

      <Section
        id="steps"
        title="Steps"
        description="Cordon, drain, upgrade and uncordon per node, to scale over the rollout. The current step is highlighted."
      >
        <StepTimeline detail={rollout} now={now} />
      </Section>

      <Section
        id="cohorts"
        title="Cohort comparison"
        description="Upgraded nodes against those not upgraded yet. A gap that opens after a step points at the upgrade."
      >
        <CohortComparison rollout={rollout} reasons={reasons.detections} />
      </Section>

      <Section id="risk" title="Risk history">
        <RiskHistory history={rollout.history} thresholds={rollout.thresholds} />
      </Section>

      <Section
        id="detections"
        title="Detections"
        description="Detections tied to this rollout: step and cohort modes, and baseline detections on a node inside or just after its own upgrade step. Updates live."
      >
        <RolloutDetections rollout={rollout} now={now} />
      </Section>
    </>
  );
}

/**
 * Route `/rollouts/:id`: one rollout while it happens or after it ended (docs/specs/ui-design.md,
 * "Rollout monitor"): a banner while pause is recommended, the summary, the recommendation and
 * its reasons, the step timeline, the cohort chart, risk over time and the tied detections.
 * Updates live from SSE and polls while watched.
 */
export function RolloutMonitorView() {
  const { id = '' } = useParams();
  const query = useRollout(id);
  const now = useNow(5_000);
  const missing = isApiError(query.error) && (query.error.notFound || query.error.status === 422) && !query.data;
  const known = useKnownRollout(id);
  const rollout = query.data ?? known;
  const title = rollout ? `Rollout ${versionsText(rollout)}` : 'Rollout';

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title={title}
          documentTitle={rollout ? title : `Rollout ${id}`}
          breadcrumbs={CRUMBS}
          description={
            rollout ? (
              rollout.name ? (
                <>
                  RolloutMonitor <Mono>{rollout.name}</Mono>
                </>
              ) : (
                'Tracked without a RolloutMonitor.'
              )
            ) : undefined
          }
        />
        {missing ? (
          <Notice kind="error" title="Rollout not found" body={`Core has no rollout with the id ${id}. ${describeError(query.error)}`} />
        ) : (
          <DataNotices query={query} what="this rollout" />
        )}
        <Loads pending={query.isPending} skeleton={<SummaryLoading what={`rollout ${id}`} />}>
          {query.data ? <RolloutBody rollout={query.data} now={now} /> : null}
        </Loads>
      </Column>
    </Grid>
  );
}
