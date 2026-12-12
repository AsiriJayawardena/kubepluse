import { Loading } from '@carbon/react';

/** Shown while a lazy route (such as /__design) loads on first navigation. */
export function RouteLoading() {
  return <Loading withOverlay={false} small description="Loading" />;
}
