/**
 * Which SSE events raise which notification (docs/specs/ui-design.md, "What raises what"). The
 * `recommendation.changed` rows are in place, with the rollout monitor:
 *
 * | to            | kind    | surface                                                    |
 * |---------------|---------|------------------------------------------------------------|
 * | `pause`       | error   | toast (none on that rollout's page: it shows a banner) + panel |
 * | `investigate` | warning | toast + panel                                              |
 * | `continue`    | info    | panel                                                      |
 *
 * The other rows (findings, assessments, detections, remediations, agents, incidents, analyses)
 * join with the notification panel in Phase 4. Event data is untrusted input, read defensively.
 */
import type { NotifyInput } from '../components/feedback';
import { formatRisk } from '../lib/risk';
import { rolloutHref } from '../lib/links';
import type { StreamEvent } from './stream';

type Action = 'continue' | 'investigate' | 'pause';

const ACTION_LABEL: Readonly<Record<Action, string>> = {
  continue: 'Continue',
  investigate: 'Investigate',
  pause: 'Pause rollout',
};

function record(data: unknown): Record<string, unknown> {
  return typeof data === 'object' && data !== null ? (data as Record<string, unknown>) : {};
}

function asAction(value: unknown): Action | null {
  return value === 'continue' || value === 'investigate' || value === 'pause' ? value : null;
}

function recommendationChanged(data: unknown): NotifyInput | null {
  const d = record(data);
  const action = asAction(d.action);
  if (!action) return null;
  const id = typeof d.rollout_id === 'string' && d.rollout_id !== '' ? d.rollout_id : null;
  const previous = asAction(d.previous);
  const risk = typeof d.risk === 'number' && Number.isFinite(d.risk) ? `Risk ${formatRisk(d.risk)}` : null;
  const was = previous ? `was ${ACTION_LABEL[previous]}` : null;
  const facts = [risk, was].filter(Boolean).join(', ');
  const link = id ? { to: rolloutHref(id), label: 'Open rollout monitor' } : undefined;

  switch (action) {
    case 'pause':
      return {
        kind: 'error',
        surface: 'toast',
        title: 'Rollout: pause recommended',
        body: `${facts ? `${facts}. ` : ''}KubePulse never pauses a rollout itself: pause it with your upgrade tool and look at the reasons.`,
        link,
        quietOn: id ? rolloutHref(id) : undefined,
      };
    case 'investigate':
      return {
        kind: 'warning',
        surface: 'toast',
        title: 'Rollout: investigate',
        body: `${facts ? `${facts}. ` : ''}Upgraded nodes behave unlike the rest; check the reasons before the next step.`,
        link,
      };
    case 'continue':
      return {
        kind: 'info',
        surface: 'panel',
        title: 'Rollout: continue',
        body: facts ? `${facts}.` : undefined,
        link,
      };
  }
}

/** The notification an event raises, or null when it raises none. */
export function notificationFor(event: StreamEvent): NotifyInput | null {
  switch (event.type) {
    case 'recommendation.changed':
      return recommendationChanged(event.data);
    default:
      return null;
  }
}
