import { HeaderPanel, IconButton, Link, Select, SelectItem } from '@carbon/react';
import { CheckmarkFilled, Close, ErrorFilled, InformationFilled, WarningFilled, type CarbonIconType } from '@carbon/icons-react';
import { forwardRef, useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { Link as RouterLink } from 'react-router';

import { useTimeline } from '../../api/hooks';
import { useNow } from '../../lib/useNow';
import { DataNotices } from '../data/DataNotices';
import { EmptyState, Loading } from '../data/states';
import { Timestamp } from '../data/Timestamp';
import { kindIconDescription, type FeedbackKind } from './kinds';
import { useNotificationState, useNotificationStore } from './notificationContext';
import type { NotificationTopic } from './notificationStore';
import { byDay, matchesFilter, PANEL_HOURS, PANEL_TYPES, panelEntries, type PanelEntry, type PanelFilter } from './panelEntries';
import './notificationPanel.scss';

/** The icons Carbon gives the same kinds in a toast. */
const ICONS: Readonly<Record<FeedbackKind, CarbonIconType>> = {
  info: InformationFilled,
  success: CheckmarkFilled,
  warning: WarningFilled,
  error: ErrorFilled,
};

const TOPICS: readonly { value: NotificationTopic | 'all'; label: string }[] = [
  { value: 'all', label: 'All kinds' },
  { value: 'incident', label: 'Incidents' },
  { value: 'finding', label: 'Findings' },
  { value: 'detection', label: 'Detections' },
  { value: 'suggestion', label: 'AI suggestions' },
  { value: 'fix', label: 'Fixes' },
  { value: 'rollout', label: 'Rollouts' },
  { value: 'other', label: 'Other' },
];

const KINDS: readonly { value: PanelFilter['kind']; label: string }[] = [
  { value: 'all', label: 'All severities' },
  { value: 'error', label: 'Errors' },
  { value: 'warning', label: 'Warnings' },
  { value: 'info', label: 'Information' },
];

const TIMELINE = { windowHours: PANEL_HOURS, types: PANEL_TYPES, actor: 'all' } as const;
/** Low-risk detections are left out (panelEntries.ts) and can fill whole pages of the timeline, so the panel reads on. */
const ENOUGH = 20;
const MOST_PAGES = 5;

function Entry({ entry, now, onFollow }: { entry: PanelEntry; now: number; onFollow: () => void }) {
  const Icon = ICONS[entry.kind];
  return (
    <li className={entry.to ? 'kp-panel__item kp-panel__item--link' : 'kp-panel__item'}>
      <Icon size={20} className={`kp-panel__icon kp-panel__icon--${entry.kind}`} aria-label={kindIconDescription[entry.kind]} />
      <div className="kp-panel__text">
        {entry.to ? (
          <Link as={RouterLink} to={entry.to} className="kp-panel__title" onClick={onFollow}>
            {entry.title}
          </Link>
        ) : (
          <p className="kp-panel__title">{entry.title}</p>
        )}
        {entry.body ? <p className="kp-panel__body">{entry.body}</p> : null}
        <p className="kp-panel__time">
          <Timestamp iso={new Date(entry.at).toISOString()} relativeTo={now} />
          {entry.isNew ? <span className="kp-visually-hidden">, new</span> : null}
        </p>
      </div>
      {entry.isNew ? <span className="kp-panel__dot" aria-hidden="true" /> : null}
    </li>
  );
}

export interface NotificationPanelProps {
  leaving: boolean;
  /** The header's bell: a click on it is no click outside, and it takes the focus back. */
  bell: RefObject<HTMLElement | null>;
}

/**
 * The notification panel (docs/specs/ui-design.md, "Notification panel"): Carbon's HeaderPanel with
 * this session's notifications and core's timeline for the last 24 hours, by day, newest first. Not a
 * modal: Escape, a click elsewhere, focus that moves on or a followed link closes it. Loaded when it
 * is first opened (NotificationCenter.tsx).
 */
export const NotificationPanel = forwardRef<HTMLDivElement, NotificationPanelProps>(function NotificationPanel({ leaving, bell }, ref) {
  const store = useNotificationStore();
  const { history, unread } = useNotificationState();
  const [filter, setFilter] = useState<PanelFilter>({ topic: 'all', kind: 'all' });
  const now = useNow(30_000);
  const timeline = useTimeline(TIMELINE);
  const heading = useRef<HTMLHeadingElement>(null);
  const panel = useRef<HTMLElement | null>(null);

  const entries = useMemo(
    () => panelEntries(history, unread, timeline.data?.pages.flatMap((page) => page.items) ?? []),
    [history, unread, timeline.data],
  );
  const shown = entries.filter((entry) => matchesFilter(entry, filter));

  const { hasNextPage, isFetching, fetchNextPage } = timeline;
  const more = hasNextPage && !timeline.isError;
  const pages = timeline.data?.pages.length ?? 0;
  const reading = more && shown.length < ENOUGH && pages < MOST_PAGES;
  useEffect(() => {
    // Asked again for every page: one that comes at once may never show as being fetched.
    if (reading && !isFetching) void fetchNextPage();
  }, [reading, isFetching, pages, fetchNextPage]);

  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
    panel.current = heading.current?.closest<HTMLElement>('.kp-panel') ?? null;
  }, []);

  useEffect(() => {
    if (leaving) return undefined;
    const outside = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!panel.current?.contains(target) && !bell.current?.contains(target)) store?.closePanel();
    };
    document.addEventListener('pointerdown', outside, true);
    return () => document.removeEventListener('pointerdown', outside, true);
  }, [leaving, bell, store]);

  function closeByHand() {
    store?.closePanel();
    bell.current?.focus();
  }

  return (
    <HeaderPanel ref={ref} expanded addFocusListeners={false} className="kp-panel" data-kp-leaving={leaving || undefined}>
      <div
        role="region"
        aria-label="Notification panel"
        className="kp-panel__all"
        onKeyDown={(event) => {
          if (event.key !== 'Escape') return;
          event.stopPropagation();
          closeByHand();
        }}
        onBlur={(event) => {
          const to = event.relatedTarget;
          if (to && !event.currentTarget.contains(to) && !bell.current?.contains(to)) store?.closePanel();
        }}
      >
        <div className="kp-panel__head">
          <h2 ref={heading} tabIndex={-1} className="kp-panel__heading">
            Notifications
          </h2>
          <IconButton kind="ghost" size="sm" label="Close" align="bottom-end" onClick={closeByHand}>
            <Close />
          </IconButton>
        </div>
        <div className="kp-panel__filters">
          <Select
            id="kp-panel-topic"
            labelText="Kind"
            size="sm"
            value={filter.topic}
            onChange={(e) => setFilter({ ...filter, topic: e.target.value as PanelFilter['topic'] })}
          >
            {TOPICS.map((t) => (
              <SelectItem key={t.value} value={t.value} text={t.label} />
            ))}
          </Select>
          <Select
            id="kp-panel-kind"
            labelText="Severity"
            size="sm"
            value={filter.kind}
            onChange={(e) => setFilter({ ...filter, kind: e.target.value as PanelFilter['kind'] })}
          >
            {KINDS.map((k) => (
              <SelectItem key={k.value} value={k.value} text={k.label} />
            ))}
          </Select>
        </div>
        <div className="kp-panel__list">
          <DataNotices query={timeline} what="the last 24 hours" />
          {/* Polite: a notification that arrives while the panel is open raises no toast. */}
          <div aria-live="polite" aria-relevant="additions">
            {byDay(shown).map(({ day, entries: ofDay }) => (
              <section key={day} aria-label={day}>
                <h3 className="kp-panel__day">{day === new Date(now).toISOString().slice(0, 10) ? `Today, ${day}` : day}</h3>
                <ol>
                  {ofDay.map((entry) => (
                    <Entry key={entry.id} entry={entry} now={now} onFollow={() => store?.closePanel()} />
                  ))}
                </ol>
              </section>
            ))}
          </div>
          {timeline.isPending || (reading && shown.length === 0) ? (
            <Loading what="the last 24 hours" />
          ) : shown.length === 0 ? (
            entries.length === 0 ? (
              timeline.isError ? null : more ? (
                <EmptyState title="Nothing among the newest entries">The timeline has the rest of the last 24 hours.</EmptyState>
              ) : (
                <EmptyState title="Nothing in the last 24 hours">Findings, incidents, detections and suggestions show up here.</EmptyState>
              )
            ) : (
              <EmptyState title="Nothing matches">Choose another kind or severity.</EmptyState>
            )
          ) : null}
        </div>
        <p className="kp-panel__foot">
          {more && !reading ? 'There is more in the last 24 hours. ' : null}
          <Link as={RouterLink} to="/timeline" onClick={() => store?.closePanel()}>
            Open the timeline
          </Link>
        </p>
      </div>
    </HeaderPanel>
  );
});
