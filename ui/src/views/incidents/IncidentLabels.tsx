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
