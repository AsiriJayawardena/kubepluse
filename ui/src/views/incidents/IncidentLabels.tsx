import { Tools } from '@carbon/icons-react';
import { Tag } from '@carbon/react';

import type { IncidentState } from '../../api/types';
import { StateLabel } from '../../components/status/StateLabel';
import { incidentStateView } from './incidentModel';

/** Open (triangle), open and re-opened, or resolved (checkmark): icon shape plus text. */
export function IncidentStateLabel({ incident }: { incident: { state: IncidentState; reopened_at?: string | null } }) {
  return <StateLabel {...incidentStateView(incident)} />;
}

/** A quiet blue tag: one of the incident's nodes is in a watched rollout's upgraded cohort. */
export function DuringRolloutTag() {
  return (
    <Tag type="blue" size="sm" className="kp-incident-tag">
      During rollout
    </Tag>
  );
}

/**
 * A gray tag with a wrench: the incident's signals started during planned maintenance (a cordon).
 * Reported, not hidden; the icon and the words carry it, not colour.
 */
export function PlannedMaintenanceTag() {
  return (
    <Tag type="gray" size="sm" className="kp-incident-tag" renderIcon={Tools}>
      Planned maintenance
    </Tag>
  );
}
