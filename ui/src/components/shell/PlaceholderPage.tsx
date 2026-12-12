import { Column, Grid } from '@carbon/react';
import type { ReactNode } from 'react';

import { PageHeader } from './PageHeader';

export interface PlaceholderPageProps {
  title: string;
  description: ReactNode;
  /** What the finished view shows, from the route table in the dashboard-ui skill. */
  planned: readonly string[];
}

/** Placeholder for a view that is built in Phase 4 (docs/roadmap.md). */
export function PlaceholderPage({ title, description, planned }: PlaceholderPageProps) {
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title={title} description={description} />
        <section className="kp-page__section" aria-labelledby="kp-planned">
          <h2 id="kp-planned" className="kp-page__section-title">
            Planned for Phase 4
          </h2>
          <ul className="kp-placeholder__list">
            {planned.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      </Column>
    </Grid>
  );
}
