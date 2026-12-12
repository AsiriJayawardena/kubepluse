import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/nodes`. */
export function NodesView() {
  return (
    <PlaceholderPage
      title="Nodes"
      description="Every node with its version, cohort, readiness and risk."
      planned={['Node table: version, cohort, ready, risk, facts summary, report freshness']}
    />
  );
}
