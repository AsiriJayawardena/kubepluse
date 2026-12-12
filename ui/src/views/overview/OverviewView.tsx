import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/`. */
export function OverviewView() {
  return (
    <PlaceholderPage
      title="Cluster overview"
      description="Cluster health, findings and active rollouts at a glance."
      planned={[
        'Tiles: version, node readiness, findings by severity, active rollouts with their recommendation, silent agents, last assessment',
        'Primary action: Run assessment (when the auth mode allows writes)',
      ]}
    />
  );
}
