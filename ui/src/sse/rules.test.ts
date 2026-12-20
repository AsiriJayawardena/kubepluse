import { afterEach, describe, expect, it } from 'vitest';

import { markOwnSettingsWrite, resetOwnWrites } from './ownWrites';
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

const opened = (severity: string, extra: Record<string, unknown> = {}) =>
  event('incident.opened', {
    id: 'i_a14e1d2c3b4f5061',
    entity_kind: 'workload',
    entity: 'apps/Deployment/shop/web',
    type: 'image_pull',
    severity,
    opened_at: '2026-12-15T12:40:00Z',
    reopened: false,
    ...extra,
  });

// One row per `incident.*` line of docs/specs/ui-design.md, "What raises what".
describe('notificationFor: incident.*', () => {
  it.each(['critical', 'high'])('opened at %s: an error toast with a link to the incident, quiet on its own page', (severity) => {
    expect(notificationFor(opened(severity))).toEqual({
      kind: 'error',
      surface: 'toast',
      title: `${severity.charAt(0).toUpperCase()}${severity.slice(1)} incident: Image pull failure on Deployment shop/web`,
      body: 'Opened 2026-12-15 12:40:00 UTC. The incident page names the likely cause and the changes made just before.',
      link: { to: '/incidents/i_a14e1d2c3b4f5061', label: 'View incident' },
      quietOn: '/incidents/i_a14e1d2c3b4f5061',
    });
  });

  it('opened at medium: a warning toast; at low: a warning in the panel only', () => {
    expect(notificationFor(opened('medium'))).toMatchObject({ kind: 'warning', surface: 'toast', title: 'Medium incident: Image pull failure on Deployment shop/web' });
    expect(notificationFor(opened('low'))).toMatchObject({ kind: 'warning', surface: 'panel', link: { to: '/incidents/i_a14e1d2c3b4f5061', label: 'View incident' } });
  });

  it('a re-open says so, and names a node or the cluster in words', () => {
    const reopened = notificationFor(opened('high', { reopened: true, entity_kind: 'node', entity: '/Node//worker-2', type: 'node_down' }));
    expect(reopened).toMatchObject({ kind: 'error', surface: 'toast', title: 'High incident re-opened: Node down on node worker-2' });
    expect(reopened?.body).toMatch(/^It had resolved, and its signals came back\./);
    expect(notificationFor(opened('critical', { entity_kind: 'cluster', entity: 'cluster', type: 'network' }))?.title).toBe(
      'Critical incident: Network problem on the cluster',
    );
  });

  it('resolved: info in the panel; updated: nothing', () => {
    expect(
      notificationFor(event('incident.resolved', { id: 'i_d0e5011a2b3c4d5e', entity_kind: 'workload', entity: 'apps/StatefulSet/data/cache', type: 'oom', severity: 'medium', resolved_at: '2026-12-14T12:00:00Z' })),
    ).toEqual({
      kind: 'info',
      surface: 'panel',
      title: 'Incident resolved: Out of memory on StatefulSet data/cache',
      body: 'Resolved 2026-12-14 12:00:00 UTC.',
      link: { to: '/incidents/i_d0e5011a2b3c4d5e', label: 'View incident' },
    });
    expect(notificationFor(event('incident.updated', { id: 'i_a14e1d2c3b4f5061', severity: 'critical', fields: ['severity'] }))).toBeNull();
  });

  it('reads untrusted data defensively', () => {
    expect(notificationFor(event('incident.opened', 'junk'))).toEqual({
      kind: 'warning',
      surface: 'panel',
      title: 'Incident opened',
      body: 'The incident page names the likely cause and the changes made just before.',
      link: undefined,
      quietOn: undefined,
    });
    expect(notificationFor(opened('severe', { type: 'explode', entity_kind: 'pod' }))).toMatchObject({ surface: 'panel', title: 'Incident opened' });
    expect(notificationFor(event('incident.resolved', null))?.title).toBe('Incident resolved');
  });
});

const analysis = (state: string, outcome: string | null, extra: Record<string, unknown> = {}) =>
  event('analysis.updated', { id: 'a_51400a1b2c3d4e5f', incident_id: 'i_a14e1d2c3b4f5061', state, outcome, ...extra });

// One row per `analysis.updated` line of docs/specs/ui-design.md, "What raises what".
describe('notificationFor: analysis.updated', () => {
  it('completed ok: an info toast with "View analysis", quiet on that incident’s own page', () => {
    expect(notificationFor(analysis('completed', 'ok'))).toEqual({
      kind: 'info',
      surface: 'toast',
      title: 'Incident explanation ready',
      body: 'The model named a probable cause with its evidence, and KubePulse checked every suggested action. Advise only: nothing is applied.',
      link: { to: '/incidents/i_a14e1d2c3b4f5061#explain', label: 'View analysis' },
      quietOn: '/incidents/i_a14e1d2c3b4f5061',
    });
  });

  it('completed insufficient_context: an info toast', () => {
    expect(notificationFor(analysis('completed', 'insufficient_context'))).toMatchObject({
      kind: 'info',
      surface: 'toast',
      title: 'Incident explanation: not enough evidence',
      link: { to: '/incidents/i_a14e1d2c3b4f5061#explain', label: 'View analysis' },
      quietOn: '/incidents/i_a14e1d2c3b4f5061',
    });
  });

  it('completed rejected, or failed: a warning toast that stays', () => {
    expect(notificationFor(analysis('completed', 'rejected'))).toMatchObject({ kind: 'warning', surface: 'toast', title: 'Incident explanation rejected' });
    expect(notificationFor(analysis('failed', null))).toMatchObject({
      kind: 'warning',
      surface: 'toast',
      title: 'Incident explanation failed',
      quietOn: '/incidents/i_a14e1d2c3b4f5061',
    });
  });

  it('queued and running raise nothing: the incident page updates in place', () => {
    expect(notificationFor(analysis('queued', null))).toBeNull();
    expect(notificationFor(analysis('running', null))).toBeNull();
  });

  it('reads untrusted data defensively', () => {
    expect(notificationFor(event('analysis.updated', 'junk'))).toBeNull();
    expect(notificationFor(analysis('completed', 'explode'))).toBeNull();
    expect(notificationFor(analysis('completed', 'ok', { incident_id: 42 }))).toMatchObject({ kind: 'info', link: undefined, quietOn: undefined });
  });
});

describe('notificationFor: other events', () => {
  it.each(['rollout.updated', 'finding.created', 'detection.created', 'incident.updated', 'remediation.updated', 'something.else'])('%s raises nothing yet', (type) => {
    expect(notificationFor(event(type, { action: 'pause', severity: 'critical' }))).toBeNull();
  });
});

describe('notificationFor: settings.changed', () => {
  afterEach(() => resetOwnWrites());

  it('toasts that someone else changed a setting, links to Settings, and is quiet there', () => {
    expect(notificationFor(event('settings.changed', { keys: ['remediation.mode'], pending_restart: ['incidents.openAfterSeconds'] }))).toEqual({
      kind: 'info',
      surface: 'toast',
      title: 'Settings changed',
      body: 'remediation.mode was changed by someone else. 1 setting is waiting for a core restart.',
      link: { to: '/settings#configuration', label: 'View settings' },
      quietOn: '/settings',
    });
    expect(notificationFor(event('settings.changed', { keys: ['a', 'b'], pending_restart: [] }))?.body).toBe('2 settings were changed by someone else.');
  });

  it('raises nothing for this tab\'s own write, and reads junk defensively', () => {
    markOwnSettingsWrite();
    expect(notificationFor(event('settings.changed', { keys: ['remediation.mode'], pending_restart: [] }))).toBeNull();
    resetOwnWrites();
    expect(notificationFor(event('settings.changed', 'junk'))).toMatchObject({ title: 'Settings changed', body: 'A setting was changed by someone else.' });
  });
});
