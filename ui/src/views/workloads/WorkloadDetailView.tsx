import { Column, Grid } from '@carbon/react';
import { useParams } from 'react-router';

import { Section } from '../../components/data/Section';
import { PlaceholderPage } from '../../components/shell/PlaceholderPage';
import { useNow } from '../../lib/useNow';
import { RecentEvents } from '../events/RecentEvents';

/**
 * Route `/workloads/:ns/:kind/:name`. The page is still a placeholder, but the Kubernetes Events
 * for the workload and its pods are real (docs/specs/ui-design.md, "Kubernetes Events").
 */
export function WorkloadDetailView() {
  const { ns = '', kind = '', name = '' } = useParams();
  const now = useNow(5_000);
  return (
    <>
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
      <Grid>
        <Column sm={4} md={8} lg={16}>
          <Section
            id="events"
            title="Recent events"
            description="Kubernetes Events about this workload and its pods, Warnings first. Core refreshes this list every 30 seconds."
          >
            <RecentEvents target={{ workload: { namespace: ns, kind, name } }} now={now} what="this workload's events" />
          </Section>
        </Column>
      </Grid>
    </>
  );
}
