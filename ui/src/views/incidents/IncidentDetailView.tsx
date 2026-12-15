import { useParams } from 'react-router';

import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/incidents/:id`. Not available yet (docs/specs/api.md, "Phasing"). */
export function IncidentDetailView() {
  const { id = '' } = useParams();
  return (
    <PlaceholderPage
      title="Incident detail"
      description={
        <>
          Incident <code className="kp-code">{id}</code>. Not available yet: core does not serve incidents in this
          release.
        </>
      }
      planned={[
        'Likely-cause banner from the incident rules',
        'One timeline: changes, then events, then detections',
        'Evidence: events, pod or node status, linked changes with their diffs, new log templates',
        'Explain with AI (when allowed), with citations, per-action checks and undo notes',
      ]}
    />
  );
}
