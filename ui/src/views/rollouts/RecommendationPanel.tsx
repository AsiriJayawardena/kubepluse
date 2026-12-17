import { InlineLoading, Link } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import type { Detection } from '../../api/detections';
import type { DetectionsById } from '../../api/hooks/rollouts';
import type { RolloutDetail } from '../../api/types';
import { DETECTOR_LABEL } from '../../components/charts/detectionMarkers';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { RiskLabel } from '../../components/status/RiskLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { formatRisk } from '../../lib/risk';
import { nodeHref } from '../../lib/links';
import { SignalList } from '../detections/DetectionsTable';
import { RecommendationLabel } from './RolloutLabels';

/** Reasons shown with their detection; the rest are counted (they are in the detections list). */
export const MAX_REASONS_SHOWN = 10;

const MODE_TEXT: Readonly<Record<string, string>> = { baseline: 'baseline mode', step: 'step mode', cohort: 'cohort mode' };

function ReasonItem({ detection, now }: { detection: Detection; now: number }) {
  return (
    <li className="kp-reasons__item" id={`reason-${detection.id}`}>
      <div className="kp-reasons__head">
        <RiskLabel risk={detection.risk} />
        <span>
          {DETECTOR_LABEL[detection.detector] ?? detection.detector}, {MODE_TEXT[detection.mode] ?? detection.mode}, on{' '}
          {detection.entity_kind === 'node' ? (
            <Link as={RouterLink} to={nodeHref(detection.entity, 'detections')}>
              {detection.entity}
            </Link>
          ) : (
            'the cluster'
          )}
        </span>
        <span className="kp-muted">
          <Timestamp iso={detection.ts} relativeTo={now} />
        </span>
      </div>
      <p className="kp-reasons__explanation">{detection.explanation}</p>
      <SignalList detection={detection} />
      <p className="kp-reasons__id">
        <Mono>{detection.id}</Mono>
      </p>
    </li>
  );
}

/**
 * The latest recommendation: the action after hysteresis with its risk, since when, whether it is
 * clearing or rising, and the detections behind it with their explanations and signals. A rollout
 * with no scored window says so ("Not evaluated"), never Continue.
 */
export function RecommendationPanel({ rollout, reasons, now }: { rollout: RolloutDetail; reasons: DetectionsById; now: number }) {
  const rec = rollout.recommendation ?? null;
  if (!rec) {
    return (
      <div className="kp-recommendation">
        <StateLabel state="unknown" label="Not evaluated" />
        <p className="kp-recommendation__text">
          {rollout.phase === 'Watching'
            ? 'No window has been scored for this rollout yet. Core tracks it (steps and cohorts below), but it needs the metrics store to score it; a recommendation appears after the first scored window.'
            : 'No window was scored while this rollout was watched, so it never had a recommendation.'}
        </p>
      </div>
    );
  }
  const ids = rec.reasons;
  const byId = new Map(reasons.detections.map((d) => [d.id, d]));
  const shown = ids.slice(0, MAX_REASONS_SHOWN);

  return (
    <div className="kp-recommendation">
      <KeyValueList
        label="Recommendation"
        items={[
          { label: 'Action', value: <RecommendationLabel recommendation={rec} explain /> },
          { label: 'Risk', value: <span className="kp-num">{`${formatRisk(rec.risk)}: this window's weighted risk`}</span> },
          {
            label: 'Since',
            value: rec.hysteresis.since ? (
              <>
                <Timestamp iso={rec.hysteresis.since} /> <span className="kp-muted">(<Timestamp iso={rec.hysteresis.since} relativeTo={now} />)</span>
              </>
            ) : null,
          },
          { label: 'Evaluated', value: rec.ts ? <Timestamp iso={rec.ts} relativeTo={now} /> : null },
        ]}
      />
      <h3 className="kp-subheading kp-reasons__title">Reasons</h3>
      {ids.length === 0 ? (
        <p className="kp-muted">
          {rec.action === 'continue'
            ? 'No detection tied to this rollout is at or above the investigate threshold in this window.'
            : 'Core sent no reason detections with this recommendation.'}
        </p>
      ) : (
        <>
          <ol className="kp-reasons" aria-label="Reason detections">
            {shown.map((id) => {
              const detection = byId.get(id);
              if (detection) return <ReasonItem key={id} detection={detection} now={now} />;
              return (
                <li key={id} className="kp-reasons__item">
                  {reasons.pending.includes(id) ? (
                    <InlineLoading description={`Loading detection ${id}`} />
                  ) : (
                    <span className="kp-muted">
                      Detection <Mono>{id}</Mono> could not be loaded; it may be past retention.
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
          {ids.length > shown.length ? (
            <p className="kp-muted">
              {ids.length - shown.length} more {ids.length - shown.length === 1 ? 'reason is' : 'reasons are'} in the{' '}
              <Link href="#detections">detections list</Link>.
            </p>
          ) : null}
        </>
      )}
    </div>
  );
}
