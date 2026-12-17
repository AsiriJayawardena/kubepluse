import { ProgressBar } from '@carbon/react';

import type { Rollout, RolloutRecommendation, RolloutStep } from '../../api/types';
import { EmptyValue } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { StateLabel } from '../../components/status/StateLabel';
import { phaseView, recommendationView, stepLabel } from './rolloutModel';

/**
 * A recommendation as a state label: Continue, Investigate or Pause rollout with the risk, plus
 * "clearing" or "rising" when the window's own level differs from the action. "Not evaluated" when
 * there is none yet (no metrics store, or no scored window). `explain` adds the trend sentence.
 */
export function RecommendationLabel({
  recommendation,
  explain = false,
}: {
  recommendation: RolloutRecommendation | null | undefined;
  explain?: boolean;
}) {
  const view = recommendationView(recommendation);
  if (!explain || !view.trendText) return <StateLabel state={view.state} label={view.label} />;
  return (
    <span className="kp-cell-stack">
      <StateLabel state={view.state} label={view.label} />
      <span className="kp-muted">{view.trendText}</span>
    </span>
  );
}

export function PhaseLabel({ rollout }: { rollout: Pick<Rollout, 'phase' | 'reason'> }) {
  return <StateLabel {...phaseView(rollout)} />;
}

/** "Drain worker-2, since 3 min ago", or an em dash before the first step. */
export function StepSummary({ step, now }: { step: RolloutStep | null | undefined; now: number }) {
  if (!step) return <EmptyValue label="No step yet" />;
  return (
    <span className="kp-cell-stack">
      <span>{stepLabel(step)}</span>
      <span className="kp-muted">
        {step.ts_end ? (
          <>
            ended <Timestamp iso={step.ts_end} relativeTo={now} />
          </>
        ) : (
          <>
            since <Timestamp iso={step.ts_start} relativeTo={now} />
          </>
        )}
      </span>
    </span>
  );
}

/** Upgraded nodes out of all, as a Carbon ProgressBar (blue; never the green finished state). */
export function CohortProgress({ cohorts, label = 'Upgraded nodes' }: { cohorts: Rollout['cohorts']; label?: string }) {
  const total = cohorts.upgraded + cohorts.pending;
  return (
    <ProgressBar
      className="kp-cohort-progress"
      label={label}
      value={cohorts.upgraded}
      max={Math.max(1, total)}
      helperText={`${cohorts.upgraded} of ${total} upgraded, ${cohorts.pending} pending`}
    />
  );
}
