import { Link } from '@carbon/react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import type { IncidentSummary } from '../../api/types';
import { KpTable } from '../../components/data/KpTable';
import { ClampedText } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { severityRank } from '../../components/status/severity';
import { incidentHref } from '../../lib/links';
import { LiveValue } from '../../motion/LiveValue';
import { DuringRolloutTag, IncidentStateLabel, PlannedMaintenanceTag } from './IncidentLabels';
import { affectedText, entityLabel, formatConfidence, INCIDENT_TYPE_LABEL } from './incidentModel';

export interface IncidentsTableProps {
  label: string;
  incidents: readonly IncidentSummary[];
  now: number;
  empty: ReactNode;
  /** Add a State column (lists that mix open and resolved incidents). */
  showState?: boolean;
  /** Leave out the entity (a node page lists its own incidents). */
  hideEntity?: boolean;
  /** Which incidents are asked for (`viewOf`), on a page with filters or several pages. */
  view?: string;
}

/**
 * Incidents, newest opened first (core's order): severity, the type and entity linking to the
 * incident, the likely cause, the rule's confidence, timing, affected pods and nodes. Cards below lg,
 * like the findings table.
 */
export function IncidentsTable({ label, incidents, now, empty, showState = false, hideEntity = false, view }: IncidentsTableProps) {
  return (
    <KpTable<IncidentSummary>
      label={label}
      rows={incidents}
      rowKey={(i) => i.id}
      cardsBelowLg
      cardTitleKey="incident"
      live={{ noun: 'incident', view }}
      columns={[
        {
          key: 'severity',
          header: 'Severity',
          sortValue: (i) => severityRank(i.severity),
          sortLabels: ['lowest first', 'highest first'],
          render: (i) => <SeverityLabel severity={i.severity} />,
        },
        {
          key: 'incident',
          header: 'Incident',
          sortValue: (i) => `${INCIDENT_TYPE_LABEL[i.type]} ${i.entity.key}`,
          render: (i) => (
            <span className="kp-cell-stack">
              <Link as={RouterLink} to={incidentHref(i.id)}>
                {hideEntity ? INCIDENT_TYPE_LABEL[i.type] : `${INCIDENT_TYPE_LABEL[i.type]}: ${entityLabel(i.entity)}`}
              </Link>
              {i.during_rollout ? <DuringRolloutTag /> : null}
              {i.during_maintenance ? <PlannedMaintenanceTag /> : null}
            </span>
          ),
        },
        ...(showState
          ? [
              {
                key: 'state',
                header: 'State',
                sortValue: (i: IncidentSummary) => i.state,
                render: (i: IncidentSummary) => <IncidentStateLabel incident={i} />,
              },
            ]
          : []),
        {
          key: 'cause',
          header: 'Likely cause',
          render: (i) => <ClampedText text={i.likely_cause} />,
        },
        {
          key: 'confidence',
          header: 'Confidence',
          sortValue: (i) => i.cause.confidence,
          sortLabels: ['lowest first', 'highest first'],
          render: (i) => (
            <span className="kp-cell-stack">
              <span className="kp-num">{formatConfidence(i.cause.confidence)}</span>
              <span className="kp-muted kp-incident-confidence-note">rule-based</span>
            </span>
          ),
        },
        {
          key: 'opened',
          header: 'Opened',
          sortValue: (i) => i.opened_at,
          sortLabels: ['oldest first', 'newest first'],
          render: (i) => (
            <span className="kp-cell-stack">
              <Timestamp iso={i.opened_at} relativeTo={now} />
              {i.reopened_at ? (
                <span className="kp-muted">
                  re-opened <Timestamp iso={i.reopened_at} relativeTo={now} />
                </span>
              ) : null}
              {i.state === 'resolved' && i.resolved_at ? (
                <span className="kp-muted">
                  resolved <Timestamp iso={i.resolved_at} relativeTo={now} />
                </span>
              ) : null}
            </span>
          ),
        },
        {
          key: 'signal',
          header: 'Last signal',
          sortValue: (i) => i.last_signal_at ?? null,
          sortLabels: ['oldest first', 'newest first'],
          render: (i) => <Timestamp iso={i.last_signal_at} relativeTo={now} missing="Not reported yet" />,
        },
        {
          key: 'affected',
          header: 'Affected',
          sortValue: (i) => i.affected.pods,
          sortLabels: ['fewest pods first', 'most pods first'],
          render: (i) => <LiveValue value={affectedText(i.affected)}>{affectedText(i.affected)}</LiveValue>,
        },
      ]}
      empty={empty}
    />
  );
}
