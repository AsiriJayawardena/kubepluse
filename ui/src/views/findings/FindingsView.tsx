import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/**
 * Route `/findings`. Provisional: the side nav needs a Findings target, but the dashboard-ui
 * route table only defines `/findings/:id`.
 */
export function FindingsView() {
  return (
    <PlaceholderPage
      title="Findings"
      description="Open and resolved findings across assessments."
      planned={['Findings across assessments and detections: severity, source, KB entry or detector, object and state, with filters, each linking to its evidence']}
      meanwhile={[{ label: 'Upgrade readiness: the findings of each assessment', to: '/readiness' }]}
    />
  );
}
