/**
 * What the notification panel lists (docs/specs/ui-design.md, "Notification panel"): this session's
 * notifications, and the findings, incidents, detections and suggestions of core's timeline for the
 * last 24 hours. Both can report the same thing; it is listed once, in the session's words.
 */
import type { Severity, TimelineItem, TimelineType } from '../../api/types';
import { findingHref, fixHref, incidentHref, nodeHref } from '../../lib/links';
import { nodeNameOf } from '../../lib/objects';
import { INVESTIGATE_RISK, riskFromTitle } from '../../lib/risk';
import type { FeedbackKind } from './kinds';
import type { AppNotification, NotificationTopic } from './notificationStore';

export const PANEL_HOURS = 24;
/** Timeline types the panel lists. */
export const PANEL_TYPES = ['finding', 'incident', 'detection', 'remediation'] as const satisfies readonly TimelineType[];

export interface PanelEntry {
  id: string;
  /** ms since the epoch. */
  at: number;
  kind: FeedbackKind;
  topic: NotificationTopic;
  title: string;
  body?: string;
  to?: string;
  /** Not seen in the panel yet. */
  isNew: boolean;
}

/** Critical is an error and high a warning; the rest is information ("What raises what"). */
export function kindOfFinding(severity: Severity | null | undefined): FeedbackKind {
  if (severity === 'critical') return 'error';
  return severity === 'high' ? 'warning' : 'info';
}

const TOPIC: Readonly<Record<(typeof PANEL_TYPES)[number], NotificationTopic>> = {
  finding: 'finding',
  incident: 'incident',
  detection: 'detection',
  remediation: 'suggestion',
};

function isPanelType(type: TimelineType): type is (typeof PANEL_TYPES)[number] {
  return (PANEL_TYPES as readonly TimelineType[]).includes(type);
}

/** The timeline's type `remediation` holds suggestions and approved fixes. */
function isFix(item: TimelineItem): boolean {
  return item.type === 'remediation' && item.ref.startsWith('fx_');
}

function fromTimeline(item: TimelineItem): PanelEntry | null {
  if (!isPanelType(item.type)) return null;
  const over = item.title.startsWith('resolved');
  let kind: FeedbackKind = 'info';
  let to: string;
  switch (item.type) {
    case 'finding':
      if (!over) kind = kindOfFinding(item.severity);
      to = findingHref(item.ref);
      break;
    case 'incident':
      if (!over) kind = item.severity === 'critical' || item.severity === 'high' ? 'error' : 'warning';
      to = incidentHref(item.ref);
      break;
    case 'detection': {
      if ((riskFromTitle(item.title) ?? 0) < INVESTIGATE_RISK) return null;
      kind = 'warning';
      const node = item.object ? (nodeNameOf(item.object) ?? (item.object.includes('/') ? null : item.object)) : null;
      to = node ? nodeHref(node, 'detections') : '/detections';
      break;
    }
    case 'remediation':
      to = isFix(item) ? fixHref(item.ref) : `/remediations/${encodeURIComponent(item.ref)}`;
      break;
  }
  return {
    id: `${item.type}-${item.ref}-${item.ts}`,
    at: Date.parse(item.ts),
    kind,
    topic: isFix(item) ? 'fix' : TOPIC[item.type],
    title: item.title.charAt(0).toUpperCase() + item.title.slice(1),
    to,
    isNew: false,
  };
}

/** The event and core's own record of the same thing can be some seconds apart. */
const SAME_WITHIN_MS = 120_000;

/** Newest first. `unread` counts the newest of `session` that the panel has not shown. */
export function panelEntries(session: readonly AppNotification[], unread: number, timeline: readonly TimelineItem[]): PanelEntry[] {
  const own = session.map(
    (n, i): PanelEntry => ({
      id: n.id,
      at: n.createdAt,
      kind: n.kind,
      topic: n.about?.topic ?? 'other',
      title: n.title,
      body: n.body,
      to: n.link?.to,
      isNew: i < unread,
    }),
  );
  const said = (item: TimelineItem, entry: PanelEntry) =>
    session.some((n) => n.about?.id === item.ref && n.about.topic === entry.topic && Math.abs(n.createdAt - entry.at) < SAME_WITHIN_MS);
  const stored = timeline.flatMap((item) => {
    const entry = fromTimeline(item);
    return entry && !said(item, entry) ? [entry] : [];
  });
  return [...own, ...stored].sort((a, b) => b.at - a.at);
}

export interface PanelFilter {
  topic: NotificationTopic | 'all';
  kind: 'all' | 'error' | 'warning' | 'info';
}

export function matchesFilter(entry: PanelEntry, filter: PanelFilter): boolean {
  if (filter.topic !== 'all' && entry.topic !== filter.topic) return false;
  if (filter.kind === 'all') return true;
  return filter.kind === (entry.kind === 'success' ? 'info' : entry.kind);
}

/** Groups by UTC day, newest first. */
export function byDay(entries: readonly PanelEntry[]): { day: string; entries: PanelEntry[] }[] {
  const days: { day: string; entries: PanelEntry[] }[] = [];
  for (const entry of entries) {
    const day = new Date(entry.at).toISOString().slice(0, 10);
    const last = days.at(-1);
    if (last?.day === day) last.entries.push(entry);
    else days.push({ day, entries: [entry] });
  }
  return days;
}
