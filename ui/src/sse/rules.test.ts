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
      about: { topic: 'rollout' },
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
      about: { topic: 'incident', id: 'i_a14e1d2c3b4f5061' },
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
      about: { topic: 'incident', id: 'i_d0e5011a2b3c4d5e' },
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
      about: { topic: 'incident', id: undefined },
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
      body: 'The model named a probable cause with its evidence, and KubePulse checked every suggested action. It is advice only: nothing was changed.',
      link: { to: '/incidents/i_a14e1d2c3b4f5061#explain', label: 'View analysis' },
      quietOn: '/incidents/i_a14e1d2c3b4f5061',
      about: { topic: 'suggestion' },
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

// One row per `assessment.updated` line of docs/specs/ui-design.md, "What raises what".
describe('notificationFor: assessment.updated', () => {
  const assessment = (data: Record<string, unknown>) => event('assessment.updated', { id: 'to-1-24', ...data });

  it('Completed: an info toast that counts the findings and links to them, quiet on Upgrade readiness', () => {
    expect(notificationFor(assessment({ phase: 'Completed', summary: { critical: 1, high: 2, medium: 0, low: 0, info: 1 } }))).toEqual({
      kind: 'info',
      surface: 'toast',
      title: 'Upgrade assessment finished',
      body: '4 findings: 1 critical, 2 high, 1 info.',
      link: { to: '/readiness?assessment=to-1-24', label: 'View findings' },
      quietOn: '/readiness',
      about: { topic: 'finding' },
    });
    expect(notificationFor(assessment({ phase: 'Completed', summary: { critical: 0, high: 0, medium: 0, low: 0, info: 0 } }))?.body).toBe(
      'No findings. The readiness page says what the assessment covered.',
    );
  });

  it('Failed: an error toast with core’s reason', () => {
    expect(notificationFor(assessment({ phase: 'Failed', reason: 'SnapshotFailed' }))).toEqual({
      kind: 'error',
      surface: 'toast',
      title: 'Upgrade assessment failed',
      body: "Core's reason: SnapshotFailed. The readiness page has the details.",
      link: { to: '/readiness?assessment=to-1-24', label: 'View assessment' },
      quietOn: '/readiness',
      about: { topic: 'finding' },
    });
  });

  it('Running raises nothing, and junk is read defensively', () => {
    expect(notificationFor(assessment({ phase: 'Running' }))).toBeNull();
    expect(notificationFor(event('assessment.updated', 'junk'))).toBeNull();
    expect(notificationFor(event('assessment.updated', { phase: 'Completed', summary: 'x' }))).toMatchObject({ body: undefined, link: undefined });
    // Counts it cannot read are left out, never shown as "no findings".
    expect(notificationFor(assessment({ phase: 'Completed', summary: { critical: '9', high: -1 } }))?.body).toBeUndefined();
  });
});

// One row per `remediation.updated` line of docs/specs/ui-design.md, "What raises what".
describe('notificationFor: remediation.updated', () => {
  const job = (data: Record<string, unknown>) =>
    event('remediation.updated', { id: 's_1', finding_id: 'f_1', valid: null, pull_request_state: null, ...data });
  const place = { link: { to: '/findings/f_1#suggestions', label: 'View suggestion' }, quietOn: '/findings/f_1' };

  it('completed and valid: an info toast, quiet on that finding’s own page', () => {
    expect(notificationFor(job({ state: 'completed', valid: true }))).toMatchObject({
      kind: 'info',
      surface: 'toast',
      title: 'Suggested fix ready to review',
      ...place,
    });
  });

  it('completed but not valid, or failed: a warning toast', () => {
    expect(notificationFor(job({ state: 'completed', valid: false }))).toMatchObject({ kind: 'warning', title: 'No usable fix suggested', ...place });
    expect(notificationFor(job({ state: 'failed' }))).toMatchObject({ kind: 'warning', title: 'Suggested fix failed', ...place });
  });

  it('raises nothing while it runs, or when only its pull request changed', () => {
    expect(notificationFor(job({ state: 'queued' }))).toBeNull();
    expect(notificationFor(job({ state: 'running' }))).toBeNull();
    expect(notificationFor(job({ state: 'completed', valid: true, pull_request_state: 'open' }))).toBeNull();
    expect(notificationFor(event('remediation.updated', 'junk'))).toBeNull();
  });
});

describe('notificationFor: rows that go to the panel alone', () => {
  it('a new medium, low or info finding: info, about that finding', () => {
    const created = (severity: string) =>
      notificationFor(event('finding.created', { id: 'f_1', kb_id: 'READINESS-PDB', severity, object: '/Node//worker-1', assessment_id: 'a_1' }));
    expect(created('medium')).toEqual({
      kind: 'info',
      surface: 'panel',
      title: 'New medium finding on Node worker-1',
      body: 'Knowledge base entry READINESS-PDB.',
      link: { to: '/findings/f_1', label: 'View finding' },
      about: { topic: 'finding', id: 'f_1' },
    });
    expect(created('info')?.surface).toBe('panel');
    // Critical and high ones share one toast (newFindings.ts).
    expect(created('critical')).toBeNull();
    expect(created('high')).toBeNull();
  });

  it('a resolved finding: info', () => {
    expect(notificationFor(event('finding.resolved', { id: 'f_1', kb_id: 'K8S-1', assessment_id: 'a_1' }))).toMatchObject({
      kind: 'info',
      surface: 'panel',
      title: 'Finding resolved',
      body: 'Knowledge base entry K8S-1 no longer applies.',
      about: { topic: 'finding', id: 'f_1' },
    });
  });

  it('a detection at investigate or above: a warning; a lower or late one: nothing', () => {
    const created = (extra: object) =>
      notificationFor(event('detection.created', { id: 'd_1', detector: 'cohort', entity_kind: 'node', entity: 'worker-1', risk: 0.72, late: false, ...extra }));
    expect(created({})).toEqual({
      kind: 'warning',
      surface: 'panel',
      title: 'Unusual behaviour on node worker-1',
      body: 'Detector cohort, risk 0.72 (Investigate).',
      link: { to: '/nodes/worker-1#detections', label: 'View detections' },
      about: { topic: 'detection', id: 'd_1' },
    });
    expect(created({ entity_kind: 'cluster', entity: 'cluster' })).toMatchObject({ title: 'Unusual behaviour in the cluster', link: { to: '/detections' } });
    expect(created({ risk: 0.59 })).toBeNull();
    expect(created({ risk: 'high' })).toBeNull();
    expect(created({ late: true })).toBeNull();
  });

  it('an agent that went silent: a warning; one that is back: info', () => {
    expect(notificationFor(event('agent.silent', { node: 'worker-2', lease_age_seconds: 95 }))).toMatchObject({
      kind: 'warning',
      surface: 'panel',
      title: 'The agent on worker-2 went silent',
      body: 'Last heartbeat 1 min ago. Its node, the network or the agent itself may be down.',
      link: { to: '/nodes/worker-2', label: 'View node' },
    });
    expect(notificationFor(event('agent.recovered', { node: 'worker-2', state: 'Reporting' }))).toMatchObject({
      kind: 'info',
      surface: 'panel',
      title: 'The agent on worker-2 reports again',
    });
  });

  it('reads untrusted data defensively', () => {
    for (const type of ['finding.created', 'detection.created']) expect(notificationFor(event(type, 'junk'))).toBeNull();
    for (const type of ['finding.resolved', 'agent.silent', 'agent.recovered']) expect(notificationFor(event(type, null))?.link).toBeUndefined();
  });

  it.each(['rollout.updated', 'incident.updated', 'something.else'])('%s raises nothing', (type) => {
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
