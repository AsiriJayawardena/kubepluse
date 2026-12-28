import { Link } from '@carbon/react';
import type { CSSProperties } from 'react';
import { Link as RouterLink } from 'react-router';

import type { RolloutDetail } from '../../api/types';
import { EmptyState } from '../../components/data/states';
import { StateLabel } from '../../components/status/StateLabel';
import { formatTimestamp } from '../../lib/format';
import { nodeHref } from '../../lib/links';
import { clockTime, formatSpan, STEP_KIND_LABEL, stepTimeline, type TimelineRow, type TimelineStep } from './rolloutModel';

const COHORT_TEXT: Readonly<Record<'upgraded' | 'pending', string>> = { upgraded: 'Upgraded', pending: 'Pending' };

/**
 * The drawn part of a row: each step as a bar on its kind's lane, to scale over the rollout's span.
 * Decorative (aria-hidden): the list under it says the same in text.
 */
function Track({ row }: { row: TimelineRow }) {
  return (
    <div className="kp-steps__track" aria-hidden="true" style={{ '--kp-steps-lanes': Math.max(1, row.lanes) } as CSSProperties}>
      {row.steps.map((s) => (
        <span
          key={s.step.id}
          className={`kp-steps__bar${s.active ? ' kp-steps__bar--active' : ''}`}
          title={`${STEP_KIND_LABEL[s.step.kind]}, ${clockTime(s.step.ts_start)}`}
          style={{
            insetInlineStart: `${s.offset.toFixed(3)}%`,
            inlineSize: `${s.width.toFixed(3)}%`,
            insetBlockStart: `calc(${s.lane} * var(--kp-steps-lane))`,
          }}
        />
      ))}
    </div>
  );
}

function StepText({ s }: { s: TimelineStep }) {
  const label = STEP_KIND_LABEL[s.step.kind];
  return (
    <li className="kp-steps__step">
      <span className="kp-steps__kind">{label}</span>{' '}
      <time dateTime={s.step.ts_start} title={formatTimestamp(s.step.ts_start) ?? undefined}>
        {clockTime(s.step.ts_start)}
      </time>
      {s.open ? (
        <>
          {' '}
          <StateLabel
            state="progress"
            label={s.active ? `In progress, current step (${formatSpan(s.seconds)} so far)` : `In progress (${formatSpan(s.seconds)} so far)`}
            value={s.active ? 'current' : 'open'}
          />
        </>
      ) : s.step.ts_end ? (
        <span className="kp-muted">{s.seconds < 1 ? ', instant' : `, ${formatSpan(s.seconds)}`}</span>
      ) : (
        <span className="kp-muted">, end not recorded</span>
      )}
    </li>
  );
}

/**
 * The rollout's steps (cordon, drain, upgrade, uncordon, control-plane upgrade, replace), one row
 * per node: nodes with steps in the order of their first step, then nodes that have not started.
 * The current step is drawn in --kp-accent and its row is tinted (docs/specs/ui-design.md,
 * "Step timeline").
 */
export function StepTimeline({ detail, now }: { detail: RolloutDetail; now: number }) {
  const timeline = stepTimeline(detail, now);
  if (timeline.rows.length === 0) {
    return <EmptyState title="No steps yet">Core records a step when a node is cordoned, drained, upgraded or replaced.</EmptyState>;
  }
  const watching = detail.phase === 'Watching';
  return (
    <div className="kp-steps">
      <p className="kp-steps__axis" aria-hidden="true">
        <span>{clockTime(new Date(timeline.from).toISOString())}</span>
        <span>{watching ? 'now' : clockTime(new Date(timeline.to).toISOString())}</span>
      </p>
      <ol className="kp-steps__rows" aria-label="Steps by node">
        {timeline.rows.map((row) => (
          <li key={row.node} className={`kp-steps__row${row.current ? ' kp-steps__row--current' : ''}`}>
            <div className="kp-steps__node">
              <Link as={RouterLink} to={nodeHref(row.node)}>
                {row.node}
              </Link>
              {row.cohort ? <span className="kp-muted kp-steps__cohort">{COHORT_TEXT[row.cohort]}</span> : null}
            </div>
            {row.steps.length > 0 ? (
              <>
                <Track row={row} />
                <ol className="kp-steps__list" aria-label={`Steps on ${row.node}`}>
                  {row.steps.map((s) => (
                    <StepText key={s.step.id} s={s} />
                  ))}
                </ol>
              </>
            ) : (
              <p className="kp-muted kp-steps__idle">{row.cohort === 'upgraded' ? 'Upgraded, no steps recorded' : 'Not started'}</p>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
