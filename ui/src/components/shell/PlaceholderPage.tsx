import { Column, Grid, Link, Tag } from '@carbon/react';
import { ArrowRight } from '@carbon/icons-react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import { PageHeader } from './PageHeader';

export interface PlaceholderPageProps {
  title: string;
  description: ReactNode;
  /** What the finished view shows, from the route table in the dashboard-ui skill. */
  planned: readonly string[];
  /** Where the same information can be found today. */
  meanwhile?: readonly { label: string; to: string }[];
  /** Why it isn't built yet, when it isn't just "Phase 4". */
  status?: string;
}

/**
 * A view that is not built yet (docs/roadmap.md, Phase 4). Its side-nav entry is muted and tagged
 * "Soon"; the page says so plainly, lists what it will show and points to what works today, so it
 * never looks broken.
 */
export function PlaceholderPage({ title, description, planned, meanwhile, status }: PlaceholderPageProps) {
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title={title} description={description} />
        <div className="kp-placeholder">
          <p className="kp-placeholder__status">
            <Tag type="gray" size="md" className="kp-placeholder__tag">
              Soon
            </Tag>
            <span>{status ?? 'This view is planned for Phase 4 and is not built yet. Nothing here is broken.'}</span>
          </p>
          <section aria-labelledby="kp-planned">
            <h2 id="kp-planned" className="kp-page__section-title">
              What this page will show
            </h2>
            <ul className="kp-placeholder__list">
              {planned.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </section>
          {meanwhile && meanwhile.length > 0 ? (
            <section aria-labelledby="kp-meanwhile" className="kp-placeholder__meanwhile">
              <h2 id="kp-meanwhile" className="kp-page__section-title">
                Available today
              </h2>
              <ul className="kp-placeholder__links">
                {meanwhile.map((link) => (
                  <li key={link.to}>
                    <Link as={RouterLink} to={link.to} renderIcon={ArrowRight}>
                      {link.label}
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </div>
      </Column>
    </Grid>
  );
}
