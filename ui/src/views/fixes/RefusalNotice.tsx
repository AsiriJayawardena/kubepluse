import { Link } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { Notice } from '../../components/feedback';
import { fixHref } from '../../lib/links';
import type { FixRefusal } from './fixErrors';

/** Why core refused a request about a fix, with a link to the fix that is in the way. */
export function RefusalNotice({ refusal }: { refusal: FixRefusal }) {
  return (
    <div className="kp-refusal">
      <Notice kind={refusal.kind} title={refusal.title} body={refusal.body} />
      {refusal.fixId ? (
        <p className="kp-refusal__hint">
          <Link as={RouterLink} to={fixHref(refusal.fixId)}>
            Open that fix
          </Link>
        </p>
      ) : null}
    </div>
  );
}
