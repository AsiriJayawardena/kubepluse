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
      planned={['Workload table filtered by namespace and kind, each linking to its workload detail']}
    />
  );
}
