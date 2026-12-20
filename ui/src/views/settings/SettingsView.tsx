import { Column, Grid } from '@carbon/react';

import { PageHeader } from '../../components/shell/PageHeader';
import { useNow } from '../../lib/useNow';
import { AboutSection, AppearanceSection } from './ConfigSections';
import { SettingsSection } from './SettingsSection';
import { SystemHealth } from './SystemHealth';

/**
 * Route `/settings`: system health (core's `/readyz` checks), the editable runtime settings, the
 * theme, and About (`GET /about`).
 */
export function SettingsView() {
  const now = useNow(5_000);
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title="Settings" description="How core is doing, how it is configured, and what this dashboard can change." />
        <SystemHealth now={now} />
        <SettingsSection now={now} />
        <AppearanceSection />
        <AboutSection now={now} />
      </Column>
    </Grid>
  );
}
