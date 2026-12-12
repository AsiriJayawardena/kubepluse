import { useParams } from 'react-router';

import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/workloads/:ns/:kind/:name`. */
export function WorkloadDetailView() {
  const { ns = '', kind = '', name = '' } = useParams();
  return (
    <PlaceholderPage
      title="Workload detail"
      description={
        <>
          <code className="kp-code">
            {ns}/{kind}/{name}
          </code>
        </>
      }
      planned={['Risk', 'Findings', 'Log-template trends', 'Restarts']}
    />
  );
}
