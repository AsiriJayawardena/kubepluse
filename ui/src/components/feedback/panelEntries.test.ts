import { describe, expect, it } from 'vitest';

import type { TimelineItem } from '../../api/types';
import type { AppNotification } from './notificationStore';
import { byDay, matchesFilter, panelEntries } from './panelEntries';

const T = Date.parse('2026-12-27T10:00:00Z');
const item = (type: TimelineItem['type'], ref: string, title: string, extra: Partial<TimelineItem> = {}): TimelineItem => ({
  type,
  ref,
  title,
  ts: new Date(T).toISOString(),
  object: null,
  actor: null,
  severity: null,
  ...extra,
});
const notification = (id: string, extra: Partial<AppNotification> = {}): AppNotification => ({
  id,
  kind: 'info',
  title: id,
  surface: 'panel',
  createdAt: T,
  ...extra,
});

describe('panelEntries', () => {
  it('lists the session and the timeline together, newest first, and marks what is new', () => {
    const entries = panelEntries(
      [notification('n2', { createdAt: T + 1_000 }), notification('n1', { createdAt: T - 1_000 })],
      1,
      [item('finding', 'f_1', 'critical finding K8S-1 on Node cp-1', { severity: 'critical' })],
    );
    expect(entries.map((e) => [e.title, e.isNew])).toEqual([
      ['n2', true],
      ['Critical finding K8S-1 on Node cp-1', false],
      ['n1', false],
    ]);
    expect(entries[1]).toMatchObject({ kind: 'error', topic: 'finding', to: '/findings/f_1' });
  });

  it('says a thing once, in the session’s words, but keeps an earlier or later one about the same object', () => {
    const session = [notification('Critical incident', { about: { topic: 'incident', id: 'i_1' } })];
    const same = item('incident', 'i_1', 'critical image pull failure incident on Deployment shop/web', { severity: 'critical' });
    const later = { ...item('incident', 'i_1', 'resolved: image pull failure incident on Deployment shop/web'), ts: new Date(T + 600_000).toISOString() };
    expect(panelEntries(session, 0, [later, same]).map((e) => [e.title, e.kind])).toEqual([
      ['Resolved: image pull failure incident on Deployment shop/web', 'info'],
      ['Critical incident', 'info'],
    ]);
  });

  it('leaves out detections below investigate, and what is no notification', () => {
    const entries = panelEntries([], 0, [
      item('detection', 'd_1', 'cohort detection on node worker-1, risk 0.72', { object: 'worker-1' }),
      item('detection', 'd_2', 'rules detection on the cluster, risk 0.40'),
      item('change', 'c_1', 'Deployment shop/web: image changed'),
      item('remediation', 'r_1', 'suggestion for K8S-1'),
    ]);
    expect(entries.map((e) => [e.kind, e.to])).toEqual([
      ['warning', '/nodes/worker-1#detections'],
      ['info', '/remediations/r_1'],
    ]);
  });
});

describe('matchesFilter and byDay', () => {
  const entries = panelEntries(
    [
      notification('today', { kind: 'success' }),
      notification('yesterday', { kind: 'error', createdAt: T - 86_400_000, about: { topic: 'incident' } }),
    ],
    0,
    [],
  );

  it('filters by kind and severity; success is information', () => {
    const titles = (filter: Parameters<typeof matchesFilter>[1]) => entries.filter((e) => matchesFilter(e, filter)).map((e) => e.title);
    expect(titles({ topic: 'all', kind: 'all' })).toEqual(['today', 'yesterday']);
    expect(titles({ topic: 'incident', kind: 'all' })).toEqual(['yesterday']);
    expect(titles({ topic: 'all', kind: 'info' })).toEqual(['today']);
    expect(titles({ topic: 'other', kind: 'error' })).toEqual([]);
  });

  it('groups by UTC day', () => {
    expect(byDay(entries).map((d) => [d.day, d.entries.length])).toEqual([
      ['2026-12-27', 1],
      ['2026-12-26', 1],
    ]);
  });
});
