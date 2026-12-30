import { useLocation, useNavigate } from 'react-router';

import { useOverview } from '../../api/hooks';
import { useFixPolicy } from '../../api/hooks/fixes';
import { fixHref } from '../../lib/links';
import { Banner } from '../feedback/Banner';

/**
 * On every page while an undo has failed and nobody has confirmed to have seen it. It follows what core
 * stores, not the event, so a page that is opened later shows it too. The words come with the overview,
 * like the page itself, so nothing is pushed down later. The fix's own page has the details.
 */
export function FixBanner() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { data } = useOverview();
  const { data: policy } = useFixPolicy();
  const id = policy?.unacknowledged_fix_id;
  if (!data?.fixes.undo_failed || (id && pathname === fixHref(id))) return null;
  return (
    <Banner
      kind="error"
      title="The undo of a fix failed"
      body="The change may still be there. Nothing new is fixed until a person has looked at it."
      action={{ label: 'See what to do', onClick: () => void navigate(id ? fixHref(id) : '/fixes') }}
    />
  );
}
