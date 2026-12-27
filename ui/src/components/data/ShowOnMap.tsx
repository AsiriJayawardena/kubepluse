import { Button } from '@carbon/react';
import { NetworkOverlay } from '@carbon/icons-react';
import { Link as RouterLink } from 'react-router';

import { mapHref, mapPartOf } from '../../lib/links';

export interface ShowOnMapProps {
  /** The object's key: `apps/Deployment/shop/web`, `/Node//worker-1`. */
  object: string | null;
  /** A finding says which nodes it picks before and after the upgrade: the map draws lines to them. */
  picksNodes?: boolean;
}

/** Leads from a page about one object to its part of the cluster map; nothing when the map does not draw it. */
export function ShowOnMap({ object, picksNodes }: ShowOnMapProps) {
  const part = object ? mapPartOf(object, picksNodes) : null;
  if (!part) return null;
  // Not taller than the page title beside it, so a page that learns its object late does not move.
  return (
    <Button as={RouterLink} to={mapHref(part)} kind="ghost" size="sm" renderIcon={NetworkOverlay}>
      Show on the map
    </Button>
  );
}
