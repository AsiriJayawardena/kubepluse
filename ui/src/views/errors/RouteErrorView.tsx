import { Column, Grid } from '@carbon/react';
import { isRouteErrorResponse, useRouteError } from 'react-router';

import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';

function describe(error: unknown): string {
  if (isRouteErrorResponse(error)) return `${error.status} ${error.statusText}`;
  if (error instanceof Error) return error.message;
  return 'Unknown error';
}

/**
 * Route error boundary: an unexpected error while rendering or loading a route. Rendered in the
 * shell's outlet, so the header and side nav stay usable.
 */
export function RouteErrorView() {
  const error = useRouteError();
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title="Something went wrong" />
        <Notice kind="error" title="This page failed to load." body={describe(error)} />
      </Column>
    </Grid>
  );
}
