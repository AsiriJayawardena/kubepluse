import { describe, expect, it } from 'vitest';

import { notificationFor } from './rules';
import type { StreamEvent } from './stream';

const event = (type: string, data: unknown): StreamEvent => ({ type, data, id: '7' });
const changed = (action: string, previous = 'continue') =>
  event('recommendation.changed', { rollout_id: 'r_7d1e', ts: '2026-12-15T13:00:00Z', action, previous, risk: 0.86, since: '2026-12-15T13:00:00Z', reasons: ['d_1'] });

// One row per `recommendation.changed` line of docs/specs/ui-design.md, "What raises what".
describe('notificationFor: recommendation.changed', () => {
  it('to pause: an error toast, quiet on that rollout’s own page (it shows a banner), with a link to it', () => {
    expect(notificationFor(changed('pause', 'investigate'))).toEqual({
      kind: 'error',
      surface: 'toast',
      title: 'Rollout: pause recommended',
      body: 'Risk 0.86, was Investigate. KubePulse never pauses a rollout itself: pause it with your upgrade tool and look at the reasons.',
      link: { to: '/rollouts/r_7d1e', label: 'Open rollout monitor' },
      quietOn: '/rollouts/r_7d1e',
    });
  });

  it('to investigate: a warning toast', () => {
    expect(notificationFor(changed('investigate'))).toMatchObject({
      kind: 'warning',
      surface: 'toast',
      title: 'Rollout: investigate',
      link: { to: '/rollouts/r_7d1e', label: 'Open rollout monitor' },
    });
    expect(notificationFor(changed('investigate'))?.quietOn).toBeUndefined();
  });

  it('to continue: info, in the panel only', () => {
    expect(notificationFor(changed('continue', 'pause'))).toMatchObject({
      kind: 'info',
      surface: 'panel',
      title: 'Rollout: continue',
      body: 'Risk 0.86, was Pause rollout.',
    });
  });

  it('reads untrusted data defensively', () => {
    expect(notificationFor(event('recommendation.changed', 'junk'))).toBeNull();
    expect(notificationFor(event('recommendation.changed', { action: 'explode' }))).toBeNull();
    const bare = notificationFor(event('recommendation.changed', { action: 'pause' }));
    expect(bare).toMatchObject({ kind: 'error', link: undefined, quietOn: undefined });
    expect(bare?.body).toMatch(/^KubePulse never pauses/);
  });
});

describe('notificationFor: other events', () => {
  it.each(['rollout.updated', 'finding.created', 'detection.created', 'something.else'])('%s raises nothing yet', (type) => {
    expect(notificationFor(event(type, { action: 'pause', severity: 'critical' }))).toBeNull();
  });
});
