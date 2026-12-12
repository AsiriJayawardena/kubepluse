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
      planned={['Findings table with severity, phase, KB id, namespace and kind filters, each linking to its finding detail']}
    />
  );
}
