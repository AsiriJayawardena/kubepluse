import { Column, Grid } from '@carbon/react';

import { PageHeader } from '../../components/shell/PageHeader';
import { useNow } from '../../lib/useNow';
import { AboutSection, AppearanceSection, ConfigurationSection } from './ConfigSections';
import { SystemHealth } from './SystemHealth';

/**
 * Route `/settings`: system health (core's `/readyz` checks), the settings core reports (read-only
 * until core has a settings endpoint), the theme, and About.
 */
export function SettingsView() {
  const now = useNow(5_000);
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title="Settings" description="How core is doing, how it is configured, and what this dashboard can change." />
        <SystemHealth now={now} />
        <ConfigurationSection />
        <AppearanceSection />
        <AboutSection now={now} />
      </Column>
    </Grid>
  );
}
