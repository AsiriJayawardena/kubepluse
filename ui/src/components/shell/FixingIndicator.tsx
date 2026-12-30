import { HeaderGlobalAction, Menu, MenuItem, MenuItemDivider } from '@carbon/react';
import { PauseOutline, Tools } from '@carbon/icons-react';
import { useRef, useState } from 'react';
import { useNavigate } from 'react-router';

import { useWriteAccess } from '../../api/access';
import { describeError } from '../../api/client';
import { useOverview } from '../../api/hooks';
import { useFixPolicy } from '../../api/hooks/fixes';
import { useUpdateSettings } from '../../api/hooks/settings';
import { formatRelative } from '../../lib/format';
import { useNow } from '../../lib/useNow';
import { useNotificationStore } from '../feedback/notificationContext';
import { PAUSE_KEY, ResumeDialog } from './ResumeFixing';

type Anchor = { x: [number, number]; y: [number, number] };

/**
 * On every page while approved fixes are installed (docs/specs/ui-design.md, "Fixes"): whether fixing is on
 * or paused, how many plans wait, and the way to stop it. Pausing is one click. Resuming asks first.
 */
export function FixingIndicator() {
  const { data: policy } = useFixPolicy();
  const { data: overview } = useOverview();
  const { writes } = useWriteAccess();
  const update = useUpdateSettings();
  const notifications = useNotificationStore();
  const navigate = useNavigate();
  const now = useNow(30_000);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const [anchor, setAnchor] = useState<Anchor | null>(null);
  const [resuming, setResuming] = useState(false);
  if (!policy?.enabled) return null;

  const waiting = overview?.fixes.waiting ?? 0;
  const label = policy.paused ? 'Fixing paused' : waiting > 0 ? `Fixing on, ${waiting} waiting` : 'Fixing on';
  const ago = formatRelative(policy.changed_at, now);
  const who = policy.paused ? policy.pause_reason : policy.changed_by ? `Resumed by ${policy.changed_by}${ago ? `, ${ago}` : ''}` : 'On since it was installed';

  function close() {
    setAnchor(null);
    buttonRef.current?.focus();
  }

  function toggle() {
    const rect = buttonRef.current?.getBoundingClientRect();
    setAnchor(anchor || !rect ? null : { x: [rect.left, rect.right], y: [rect.top, rect.bottom] });
  }

  return (
    <>
      <HeaderGlobalAction
        ref={buttonRef}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={anchor !== null}
        isActive={anchor !== null}
        className="kp-fixing"
        onClick={toggle}
      >
        {policy.paused ? <PauseOutline size={20} /> : <Tools size={20} />}
        {waiting > 0 && !policy.paused ? (
          <span className="kp-fixing__count" aria-hidden="true">
            {waiting}
          </span>
        ) : null}
      </HeaderGlobalAction>
      <Menu label={label} open={anchor !== null} x={anchor?.x ?? 0} y={anchor?.y ?? 0} onClose={close} size="md">
        <MenuItem label={who ?? label} disabled />
        <MenuItemDivider />
        <MenuItem label={waiting > 0 ? `Open fixes (${waiting} waiting)` : 'Open fixes'} onClick={() => void navigate('/fixes')} />
        {policy.paused ? (
          <MenuItem label="Resume fixing…" disabled={writes === 'disabled'} onClick={() => setResuming(true)} />
        ) : (
          <MenuItem
            label="Pause fixing"
            disabled={writes === 'disabled' || update.isPending}
            onClick={() =>
              update.mutate(
                { set: { [PAUSE_KEY]: true }, reset: [] },
                {
                  onError: (error) =>
                    notifications?.notify({ kind: 'error', surface: 'toast', title: 'Could not pause fixing', body: describeError(error) }),
                },
              )
            }
          />
        )}
      </Menu>
      <ResumeDialog open={resuming} onClose={() => setResuming(false)} />
    </>
  );
}
