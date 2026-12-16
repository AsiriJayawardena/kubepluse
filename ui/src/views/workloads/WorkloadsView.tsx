import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/**
 * Route `/workloads`. Provisional: the side nav needs a Workloads target, but the dashboard-ui
 * route table only defines `/workloads/:ns/:kind/:name`.
 */
export function WorkloadsView() {
  return (
    <PlaceholderPage
      title="Workloads"
      description="Workloads with their risk and findings."
      planned={['Workload table (namespace, kind, name, risk, open findings, restarts) with namespace and kind filters, each linking to its detail page']}
      meanwhile={[{ label: 'Timeline: workload changes from the change journal', to: '/timeline' }]}
    />
  );
}
