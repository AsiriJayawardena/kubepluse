import { DefinitionTooltip, Link, Tag } from '@carbon/react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import type { Detection } from '../../api/detections';
import { DETECTOR_LABEL } from '../../components/charts/detectionMarkers';
import { KpTable } from '../../components/data/KpTable';
import { ClampedText, EmptyValue, Mono } from '../../components/data/text';
import { isBlank } from '../../lib/blank';
import { Timestamp } from '../../components/data/Timestamp';
import { RiskLabel } from '../../components/status/RiskLabel';
import { nodeHref } from '../../lib/links';
import { KeyValueList } from '../../components/data/KeyValueList';
import { delayText, lateDelayMinutes, lateTooltip, NODE_REPORT_NOTE } from './lateModel';

function deltaText(delta: number): string {
  const rounded = Math.round(delta * 100) / 100;
  return `${rounded > 0 ? '+' : ''}${rounded}`;
}

/** The signals behind a detection: feature, how far it moved, and how much it counted. */
export function SignalList({ detection }: { detection: Detection }) {
  if (detection.contributing_signals.length === 0) return <span className="kp-muted">No signals recorded</span>;
  return (
    <ul className="kp-code-list" aria-label="Contributing signals">
      {detection.contributing_signals.map((s, i) => (
        <li key={`${s.feature}-${s.entity}-${i}`}>
          <Mono>{s.feature}</Mono>{' '}
          <span className="kp-num">
            change {deltaText(s.delta)}, weight {Math.round(s.weight * 100) / 100}
          </span>
          {s.source === 'nodereport' ? <span className="kp-muted"> ({NODE_REPORT_NOTE})</span> : null}
        </li>
      ))}
    </ul>
  );
}

/** A gray tag: scored after the metrics store came back. The row stays at the window's `ts`. */
export function LateTag({ detection }: { detection: Detection }) {
  if (!detection.late) return null;
  return (
    <Tag type="gray" size="sm" className="kp-late-tag">
      <DefinitionTooltip definition={lateTooltip(detection)} openOnHover>
        Late
      </DefinitionTooltip>
    </Tag>
  );
}

/** What a late detection adds: when core scored it and the delay. */
function LateDetail({ detection }: { detection: Detection }) {
  const minutes = lateDelayMinutes(detection);
  return (
    <KeyValueList
      items={[
        { label: 'Window', value: <Timestamp iso={detection.ts} /> },
        { label: 'Scored at', value: <Timestamp iso={detection.evaluated_at} /> },
        { label: 'Delay', value: minutes === null ? <EmptyValue /> : delayText(minutes) },
        { label: 'Why', value: 'Scored once the metrics store was reachable again.' },
      ]}
    />
  );
}

export interface DetectionsTableProps {
  label: string;
  detections: readonly Detection[];
  /** Show the entity column (the all-detections page); node pages leave it out. */
  showEntity?: boolean;
  /** Show the mode column (baseline, step, cohort): the rollout monitor. */
  showMode?: boolean;
  now?: number;
  empty: ReactNode;
  /** Which detections are asked for (`viewOf`), on a page with filters or several pages. */
  view?: string;
}

const MODE_LABEL: Readonly<Record<string, string>> = { baseline: 'Baseline', step: 'Step', cohort: 'Cohort' };

/** Detections newest first: time, detector, risk band, explanation and contributing signals. */
export function DetectionsTable({ label, detections, showEntity = false, showMode = false, now, empty, view }: DetectionsTableProps) {
  return (
    <KpTable<Detection>
      label={label}
      rows={detections}
      rowKey={(d) => d.id}
      initialSort={{ key: 'time', direction: 'DESC' }}
      columns={[
        {
          key: 'time',
          header: 'Time',
          sortValue: (d) => d.ts,
          sortLabels: ['oldest first', 'newest first'],
          render: (d) => (
            <>
              <Timestamp iso={d.ts} relativeTo={now} /> <LateTag detection={d} />
            </>
          ),
        },
        ...(showEntity
          ? [
              {
                key: 'entity',
                header: 'Entity',
                sortValue: (d: Detection) => d.entity,
                render: (d: Detection) =>
                  d.entity_kind === 'node' ? (
                    <Link as={RouterLink} to={nodeHref(d.entity, 'detections')}>
                      {d.entity}
                    </Link>
                  ) : (
                    <span>Cluster</span>
                  ),
              },
            ]
          : []),
        { key: 'detector', header: 'Detector', sortValue: (d) => d.detector, render: (d) => DETECTOR_LABEL[d.detector] ?? d.detector },
        ...(showMode
          ? [
              {
                key: 'mode',
                header: 'Mode',
                sortValue: (d: Detection) => d.mode,
                render: (d: Detection) => MODE_LABEL[d.mode] ?? d.mode,
              },
            ]
          : []),
        {
          key: 'risk',
          header: 'Risk',
          sortValue: (d) => d.risk,
          sortLabels: ['lowest first', 'highest first'],
          render: (d) => <RiskLabel risk={d.risk} />,
        },
        {
          key: 'explanation',
          header: 'Explanation',
          render: (d) => (isBlank(d.explanation) ? <EmptyValue label="No explanation" /> : <ClampedText text={d.explanation} />),
        },
        { key: 'signals', header: 'Contributing signals', render: (d) => <SignalList detection={d} /> },
      ]}
      renderExpanded={detections.some((d) => d.late) ? (d) => (d.late ? <LateDetail detection={d} /> : null) : undefined}
      expandLabel={(d) => `Show when this detection on ${d.entity} was scored`}
      cardsBelowMd
      cardTitleKey="risk"
      live={{ noun: 'detection', view }}
      empty={empty}
    />
  );
}
