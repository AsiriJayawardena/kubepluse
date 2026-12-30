import { useLocation, useNavigate } from 'react-router';

import { useOverview } from '../../api/hooks';
import { useFix, useFixPolicy } from '../../api/hooks/fixes';
import { fixHref } from '../../lib/links';
import { fixObject } from '../../views/fixes/fixModel';
import { Banner } from '../feedback/Banner';

/**
 * On every page while an undo has failed and nobody has confirmed to have seen it. It follows what core
 * stores, not the event, so a page that is opened later shows it too. The fix's own page says it itself.
 */
export function FixBanner() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const failed = (useOverview().data?.fixes.undo_failed ?? 0) > 0;
  const { data: policy } = useFixPolicy();
  const id = failed ? (policy?.unacknowledged_fix_id ?? null) : null;
  const { data: fix } = useFix(id);
  if (!id || pathname === fixHref(id)) return null;
  const live = fix?.undo?.remaining.length ?? 0;
  const where = fix ? fixObject(fix) : null;
  return (
    <Banner
      kind="error"
      title={`The undo of a fix failed${where ? `: ${where}` : ''}`}
      body={`${live > 0 ? `${live} changed ${live === 1 ? 'value is' : 'values are'} still there. ` : 'The change may still be there. '}Nothing new is fixed until a person has looked at it.`}
      action={{ label: 'See what to do', onClick: () => void navigate(fixHref(id)) }}
    />
  );
}
