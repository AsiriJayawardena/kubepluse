import { Column, Grid } from '@carbon/react';

import { useReadiness } from '../../api/hooks/health';
import { useSettings } from '../../api/hooks/settings';
import { PageHeader } from '../../components/shell/PageHeader';
import { useNow } from '../../lib/useNow';
import { AboutSection, AppearanceSection } from './ConfigSections';
import { SettingsSection } from './SettingsSection';
import { SystemHealth } from './SystemHealth';

/**
 * Route `/settings`: system health (core's `/readyz` checks), the editable runtime settings, the
 * theme, and About (`GET /about`). Everything is asked for at once; a section shows when the one
 * above it has its content or its error, because both are long and would push it off the screen.
 */
export function SettingsView() {
  const now = useNow(5_000);
  const health = useReadiness();
  const settings = useSettings();
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title="Settings" description="How core is doing, how it is configured, and what this dashboard can change." />
        <SystemHealth now={now} />
        {health.isPending ? null : (
          <>
            <SettingsSection now={now} />
            {settings.isPending ? null : (
              <>
                <AppearanceSection />
                <AboutSection now={now} />
              </>
            )}
          </>
        )}
      </Column>
    </Grid>
  );
}
