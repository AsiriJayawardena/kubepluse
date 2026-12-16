import { useLiveStatus } from '../../sse/live';
import type { StreamStatus } from '../../sse/stream';
import { StateLabel, type StateKind } from '../status/StateLabel';

const DISPLAY: Readonly<Record<StreamStatus, { state: StateKind; label: string; help: string }>> = {
  connecting: { state: 'progress', label: 'Connecting', help: 'Connecting to the live event stream.' },
  live: { state: 'ok', label: 'Live', help: 'Receiving live updates from core.' },
  reconnecting: { state: 'progress', label: 'Reconnecting', help: 'The event stream dropped; reconnecting.' },
  offline: {
    state: 'investigate',
    label: 'Offline',
    help: 'No live updates for over 10 seconds. Data may be stale; KubePulse keeps reconnecting.',
  },
};

/**
 * Header global item showing the live-update connection: Live, Connecting, Reconnecting or
 * Offline (docs/specs/ui-design.md, "Layout" and "What raises what"). Icon shape and text carry
 * the state; it is a polite status region, so changes are announced without stealing focus.
 */
export function LiveIndicator({ compact = false }: { compact?: boolean }) {
  const { status } = useLiveStatus();
  const display = DISPLAY[status];
  // Compact (small screens): the icon shape alone is shown; the text stays for screen readers and
  // in the tooltip, so the state never rests on colour.
  return (
    <div
      className={compact ? 'kp-live kp-live--compact' : 'kp-live'}
      role="status"
      aria-label={`Live updates: ${display.label}`}
      title={`${display.label}. ${display.help}`}
    >
      <StateLabel state={display.state} label={display.label} />
    </div>
  );
}
