import { Button, Link } from '@carbon/react';
import { Link as RouterLink, useNavigate } from 'react-router';

import { useWriteAccess } from '../../api/access';
import { useAskForFix, useFixes, useFixPolicy } from '../../api/hooks/fixes';
import { Section } from '../../components/data/Section';
import { Timestamp } from '../../components/data/Timestamp';
import { StateLabel } from '../../components/status/StateLabel';
import { fixHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { describeFixRefusal } from './fixErrors';
import { fixTitle, stateView } from './fixModel';
import { RefusalNotice } from './RefusalNotice';

/** Ended ones, and a failed undo that somebody has seen, make room for a new plan. */
const OVER = new Set(['fixed', 'undone', 'superseded', 'no_action', 'refused', 'rejected', 'expired', 'failed']);

/**
 * On a finding's or an incident's page: its latest fix in one line, and the button that asks for a plan.
 * Nothing can be approved here; both lead to the fix's own page. Not shown while the feature is off and
 * there is no earlier fix.
 */
export function FindAFix({ type, id, open }: { type: 'finding' | 'incident'; id: string; open: boolean }) {
  const { writes } = useWriteAccess();
  const navigate = useNavigate();
  const { data: policy } = useFixPolicy();
  const list = useFixes({ [type]: id }, { pageSize: 1 });
  const latest = list.data?.pages[0]?.items[0];
  const ask = useAskForFix(type, id);
  const now = useNow(10_000);
  // Both answers first: a plan that waits already must not be asked for again.
  if (!policy || list.isPending || (!policy.enabled && !latest)) return null;

  const free = !latest || OVER.has(latest.state) || Boolean(latest.undo?.acknowledged);
  const possible = policy.enabled && !policy.paused && policy.unacknowledged_fix_id === null;
  return (
    <Section id="fix" title="Fix" description="KubePulse works out possible changes. Nothing is changed until a person approves one of them.">
      {latest ? (
        <p className="kp-fix-line">
          <StateLabel {...stateView(latest)} />{' '}
          <Link as={RouterLink} to={fixHref(latest.id)}>
            {fixTitle(latest)}
          </Link>{' '}
          <span className="kp-muted">
            <Timestamp iso={latest.created_at} relativeTo={now} />
          </span>
        </p>
      ) : null}
      {policy.enabled && open && free ? (
        <Button
          kind="tertiary"
          size="md"
          disabled={writes === 'disabled' || !possible || ask.isPending}
          onClick={() => ask.mutate(undefined, { onSuccess: (created) => void navigate(fixHref(created.id)) })}
        >
          {latest ? 'Find another fix' : 'Find a fix'}
        </Button>
      ) : null}
      {policy.paused ? <p className="kp-muted">{policy.pause_reason}</p> : null}
      {ask.error ? <RefusalNotice refusal={describeFixRefusal(ask.error)} /> : null}
    </Section>
  );
}
