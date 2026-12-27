import { Column, Grid, SkeletonText } from '@carbon/react';

/**
 * Shown in the page region, inside the shell, while the file of the first page loads. It stands where
 * the page's title and description will be, and only when that takes longer than a moment.
 */
export function RouteLoading() {
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <div role="status" aria-busy="true" aria-label="Loading the page" className="kp-page__header kp-comes-late">
          <SkeletonText heading width="30%" />
          <SkeletonText width="60%" />
        </div>
      </Column>
    </Grid>
  );
}
