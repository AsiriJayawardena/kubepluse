import { useLocation } from 'react-router';

import { useOverview } from '../../api/hooks';
import { behindWords } from '../../lib/behind';
import { Banner } from '../feedback/Banner';

/**
 * On every page while core cannot follow the cluster: what the page shows is then the past
 * (docs/specs/ui-design.md, "What raises what"). The cluster map says it itself, from an answer of its
 * own that is some seconds old at most. The side nav asks for the overview on every page anyway.
 */
export function BehindBanner() {
  const { pathname } = useLocation();
  const { data } = useOverview();
  if (!data?.behind || pathname === '/map') return null;
  return <Banner kind="warning" {...behindWords(data.behind)} />;
}
