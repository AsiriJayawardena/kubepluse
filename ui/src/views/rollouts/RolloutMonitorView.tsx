import { useParams } from 'react-router';

import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/rollouts/:id`. */
export function RolloutMonitorView() {
  const { id = '' } = useParams();
  return (
    <PlaceholderPage
      title="Rollout monitor"
      description={
        <>
          Rollout <code className="kp-code">{id}</code>, while it happens.
        </>
      }
      planned={[
        'Recommendation banner (continue, investigate or pause) with risk and reasons',
        'Step timeline: cordon, drain, upgrade, uncordon per node',
        'Cohort chart for the selected feature, with step markers',
        'Detections list',
      ]}
    />
  );
}
