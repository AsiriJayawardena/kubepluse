import { Column, Grid, Link } from '@carbon/react';
import { Link as RouterLink, useLocation } from 'react-router';

import { PageHeader } from '../../components/shell/PageHeader';

/** Any unknown route. */
export function NotFoundView() {
  const { pathname } = useLocation();
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Page not found"
          description={
            <>
              Nothing lives at <code className="kp-code">{pathname}</code>.
            </>
          }
        />
        <Link as={RouterLink} to="/">
          Go to the cluster overview
        </Link>
      </Column>
    </Grid>
  );
}
