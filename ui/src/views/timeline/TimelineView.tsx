import { Button, Checkbox, CheckboxGroup, Column, Grid, InlineLoading, Link, Select, SelectItem } from '@carbon/react';
import { Activity, ChevronDown, ChevronRight, Deploy, Edit, EventIncident, MagicWand, Notification, Report, Tools } from '@carbon/icons-react';
import { useId, useMemo, useState } from 'react';
import { Link as RouterLink } from 'react-router';

import { describeError } from '../../api/client';
import { LIVE_TIMELINE_TYPES, useChange, useChanges, useTimeline, type ActorFilter } from '../../api/hooks';
import { useEvents } from '../../api/hooks/events';
import type { Change, KubeEvent, TimelineItem, TimelineType } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { LiveList } from '../../components/data/LiveList';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { Mono } from '../../components/data/text';
import { EmptyState, Loading, Loads } from '../../components/data/states';
import { Timestamp } from '../../components/data/Timestamp';
import { viewOf } from '../../components/data/viewOf';
import { Notice } from '../../components/feedback';
import { RiskLabel } from '../../components/status/RiskLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { PageHeader } from '../../components/shell/PageHeader';
import { formatTimestamp } from '../../lib/format';
import { findingHref, fixHref, incidentHref, nodeHref, rolloutHref } from '../../lib/links';
import { nodeNameOf, objectKeyLabel } from '../../lib/objects';
import { riskFromTitle } from '../../lib/risk';
import { useNow } from '../../lib/useNow';
import type { Shown } from '../../motion/useLeaving';
import { rowMark } from '../../motion/useLiveRows';
import { eventObjectHref } from '../events/eventModel';
import { ChangeDetails } from './ChangeDetails';

const WINDOWS = [
  { hours: 1, label: 'Last hour' },
  { hours: 6, label: 'Last 6 hours' },
  { hours: 24, label: 'Last 24 hours' },
  { hours: 24 * 7, label: 'Last 7 days' },
] as const;

const ACTORS: readonly { value: ActorFilter; label: string }[] = [
  { value: 'user,unknown', label: 'User and unknown' },
  { value: 'user', label: 'User' },
  { value: 'unknown', label: 'Unknown' },
  { value: 'all', label: 'All, controllers included' },
];

const TYPE_LABEL: Readonly<Record<(typeof LIVE_TIMELINE_TYPES)[number], string>> = {
  change: 'Changes',
  finding: 'Findings',
  incident: 'Incidents',
  remediation: 'Suggestions and fixes',
  detection: 'Detections',
  step: 'Rollout steps',
  event: 'Events',
};

function ChangeRow({ item, change, now }: { item: TimelineItem; change: Change | undefined; now: number }) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  // Records outside the window's change page are fetched when opened.
  const fetched = useChange(item.ref, open && !change);
  const record = change ?? fetched.data;

  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <Edit size={16} aria-hidden="true" className="kp-timeline__icon" />
          Change
        </span>
        <span className="kp-timeline__title">{item.title}</span>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} /> · actor <strong>{item.actor ?? 'unknown'}</strong>
        {record ? (
          <>
            {' '}
            · tool <code className="kp-code">{record.manager ?? 'not known'}</code> · {record.category}
          </>
        ) : null}
        {item.object ? (
          <>
            {' '}
            · <Mono>{objectKeyLabel(item.object)}</Mono>
          </>
        ) : null}
      </p>
      <Button
        kind="ghost"
        size="sm"
        renderIcon={open ? ChevronDown : ChevronRight}
        iconDescription=""
        aria-expanded={open}
        aria-controls={detailsId}
        onClick={() => setOpen((v) => !v)}
        className="kp-timeline__toggle"
      >
        {open ? 'Hide details and diff' : 'Show details and diff'}
      </Button>
      <div id={detailsId} hidden={!open}>
        {open ? (
          record ? (
            <ChangeDetails change={record} />
          ) : fetched.isError ? (
            <Notice kind="error" title="Could not load this change" body={describeError(fetched.error)} onLayer />
          ) : (
            <InlineLoading description="Loading the change record" />
          )
        ) : null}
      </div>
    </>
  );
}

function FindingRow({ item, now }: { item: TimelineItem; now: number }) {
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <Report size={16} aria-hidden="true" className="kp-timeline__icon" />
          Finding
        </span>
        {item.severity ? <SeverityLabel severity={item.severity} /> : null}
        <Link as={RouterLink} to={findingHref(item.ref)} className="kp-timeline__title">
          {item.title}
        </Link>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
      </p>
    </>
  );
}

/**
 * A Warning Event at its first occurrence. Core's title already reads "<reason> on <object>: <note>
 * (n times)"; the count and reporting controller come from the stored Event when the window's
 * Events have loaded. The title links to the object when it has a page (a node or a workload).
 */
function EventRow({ item, event, now }: { item: TimelineItem; event: KubeEvent | undefined; now: number }) {
  const href = item.object ? eventObjectHref(item.object) : null;
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <Notification size={16} aria-hidden="true" className="kp-timeline__icon" />
          Event
        </span>
        <StateLabel state="investigate" label="Warning" />
        {href ? (
          <Link as={RouterLink} to={href} className="kp-timeline__title">
            {item.title}
          </Link>
        ) : (
          <span className="kp-timeline__title">{item.title}</span>
        )}
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
        {item.object ? (
          <>
            {' '}
            · <Mono>{objectKeyLabel(item.object)}</Mono>
          </>
        ) : null}
        {event ? (
          <>
            {' '}
            · <span className="kp-event-count">{event.count === 1 ? 'once' : `${event.count} times`}</span>
            {event.reporting_controller ? (
              <>
                {' '}
                · reported by <code className="kp-code">{event.reporting_controller}</code>
              </>
            ) : null}
          </>
        ) : null}
      </p>
    </>
  );
}

/** An incident opening, re-opening or resolving; the title links to the incident. */
function IncidentRow({ item, now }: { item: TimelineItem; now: number }) {
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <EventIncident size={16} aria-hidden="true" className="kp-timeline__icon" />
          Incident
        </span>
        {item.severity ? <SeverityLabel severity={item.severity} /> : null}
        <Link as={RouterLink} to={incidentHref(item.ref)} className="kp-timeline__title">
          {item.title}
        </Link>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
        {item.object ? (
          <>
            {' '}
            · <Mono>{item.object === 'cluster' ? 'the cluster' : objectKeyLabel(item.object)}</Mono>
          </>
        ) : null}
      </p>
    </>
  );
}

/** An approved fix, at the time of the change (`ref` starts with `fx_`). */
function FixRow({ item, now }: { item: TimelineItem; now: number }) {
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <Tools size={16} aria-hidden="true" className="kp-timeline__icon" />
          Fix
        </span>
        <Link as={RouterLink} to={fixHref(item.ref)} className="kp-timeline__title">
          {item.title}
        </Link>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
      </p>
    </>
  );
}

/** A finished suggestion job (`ref` is the remediation id); the link opens it on its finding. */
function RemediationRow({ item, now }: { item: TimelineItem; now: number }) {
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <MagicWand size={16} aria-hidden="true" className="kp-timeline__icon" />
          Suggestion
        </span>
        <Link as={RouterLink} to={`/remediations/${encodeURIComponent(item.ref)}`} className="kp-timeline__title">
          {item.title}
        </Link>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
        {item.object ? (
          <>
            {' '}
            · finding on <Mono>{objectKeyLabel(item.object)}</Mono>
          </>
        ) : null}
      </p>
    </>
  );
}

/** One detection episode start; the title links to the node's detections, or to the list for the cluster. */
function DetectionRow({ item, now }: { item: TimelineItem; now: number }) {
  const risk = riskFromTitle(item.title);
  const node = item.object && !item.object.includes('/') ? item.object : item.object ? nodeNameOf(item.object) : null;
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <Activity size={16} aria-hidden="true" className="kp-timeline__icon" />
          Detection
        </span>
        {risk !== null ? <RiskLabel risk={risk} /> : null}
        <Link as={RouterLink} to={node ? nodeHref(node, 'detections') : '/detections'} className="kp-timeline__title">
          {item.title}
        </Link>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
      </p>
    </>
  );
}

/** A rollout step's start; the title links to its rollout's monitor, the node to its page. */
function StepRow({ item, now }: { item: TimelineItem; now: number }) {
  const node = item.object ? nodeNameOf(item.object) : null;
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">
          <Deploy size={16} aria-hidden="true" className="kp-timeline__icon" />
          Rollout step
        </span>
        {item.rollout_id ? (
          <Link as={RouterLink} to={rolloutHref(item.rollout_id, 'steps')} className="kp-timeline__title">
            {item.title}
          </Link>
        ) : (
          <span className="kp-timeline__title">{item.title}</span>
        )}
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={item.ts} relativeTo={now} />
        {node ? (
          <>
            {' '}
            · node{' '}
            <Link as={RouterLink} to={nodeHref(node)}>
              {node}
            </Link>
          </>
        ) : null}
      </p>
    </>
  );
}

/** Items grouped by UTC day, newest first (the API's order). */
function groupByDay(shown: readonly Shown<TimelineItem>[]): { day: string; items: Shown<TimelineItem>[] }[] {
  const groups: { day: string; items: Shown<TimelineItem>[] }[] = [];
  for (const entry of shown) {
    const day = (formatTimestamp(entry.item.ts) ?? entry.item.ts).slice(0, 10);
    const last = groups.at(-1);
    if (last && last.day === day) last.items.push(entry);
    else groups.push({ day, items: [entry] });
  }
  return groups;
}

const idOf = (item: TimelineItem) => `${item.type}-${item.ref}-${item.ts}`;

/**
 * Route `/timeline`: config changes from the change journal, findings, incidents, detections,
 * rollout steps, suggestions and Warning Events on one list, newest first, with type, actor and
 * time-window filters. Updates live from SSE `change.recorded`, `finding.*`, `incident.*`,
 * `detection.created` and `rollout.updated`; core sends no SSE type for Events, so those poll.
 */
export function TimelineView() {
  const [windowHours, setWindowHours] = useState<number>(24);
  const [actor, setActor] = useState<ActorFilter>('user,unknown');
  const [types, setTypes] = useState<readonly TimelineType[]>(LIVE_TIMELINE_TYPES);
  const now = useNow(10_000);

  const params = useMemo(() => ({ windowHours, actor, types }), [windowHours, actor, types]);
  const timeline = useTimeline(params);
  const changes = useChanges({ windowHours, actor }, types.includes('change') && types.length > 0);
  const changeById = useMemo(() => new Map((changes.data?.items ?? []).map((c) => [c.id, c])), [changes.data]);
  // The window's Warning Events give each row its count and reporting controller; a failure leaves the title's own count.
  const events = useEvents({ windowHours, type: 'Warning' }, { enabled: types.includes('event'), pageSize: 500 });
  const eventById = useMemo(() => new Map((events.data?.pages ?? []).flatMap((p) => p.items).map((e) => [e.id, e])), [events.data]);
  const items = useMemo(() => timeline.data?.pages.flatMap((page) => page.items) ?? [], [timeline.data]);

  function toggleType(type: TimelineType, checked: boolean) {
    setTypes((current) =>
      checked ? LIVE_TIMELINE_TYPES.filter((t) => t === type || current.includes(t)) : current.filter((t) => t !== type),
    );
  }

  const noTypes = types.length === 0;

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Timeline"
          description="Configuration changes, Warning events, findings, incidents, detections, rollout steps and suggestions, newest first. Changes come from the change journal as they happen; updates live. Events refresh every 30 seconds."
        />

        <ResponsiveFilters
          label="Timeline filters"
          active={[types.length !== LIVE_TIMELINE_TYPES.length, actor !== 'user,unknown', windowHours !== 24].filter(Boolean).length}
        >
          <CheckboxGroup legendText="Show" className="kp-filters__types">
            {LIVE_TIMELINE_TYPES.map((type) => (
              <Checkbox
                key={type}
                id={`kp-timeline-type-${type}`}
                labelText={TYPE_LABEL[type]}
                checked={types.includes(type)}
                onChange={(_, { checked }) => toggleType(type, checked)}
              />
            ))}
          </CheckboxGroup>
          <Select
            id="kp-timeline-actor"
            labelText="Changes by"
            size="sm"
            value={actor}
            onChange={(e) => setActor(e.target.value as ActorFilter)}
            helperText="Who made a change. Controllers are hidden by default."
          >
            {ACTORS.map((a) => (
              <SelectItem key={a.value} value={a.value} text={a.label} />
            ))}
          </Select>
          <Select
            id="kp-timeline-window"
            labelText="Time window"
            size="sm"
            value={String(windowHours)}
            onChange={(e) => setWindowHours(Number(e.target.value))}
          >
            {WINDOWS.map((w) => (
              <SelectItem key={w.hours} value={String(w.hours)} text={w.label} />
            ))}
          </Select>
        </ResponsiveFilters>

        {noTypes ? (
          <EmptyState title="Nothing selected">Choose at least one kind of item to show.</EmptyState>
        ) : (
          <>
            <DataNotices query={timeline} what="the timeline" />
            <Loads pending={timeline.isPending} skeleton={<Loading what="the timeline" />}>
              {timeline.data ? (
                <>
                  <LiveList rows={items} idOf={idOf} live={{ noun: 'item', view: viewOf(timeline, params) }}>
                    {(shown) =>
                      shown.length === 0 ? (
                        <EmptyState title="Nothing in this window">
                          Widen the time window, or include controller changes under "Changes by".
                        </EmptyState>
                      ) : (
                        groupByDay(shown).map((group) => (
                          <section key={group.day} className="kp-timeline__day" aria-label={group.day}>
                            <h2 className="kp-timeline__day-title">{group.day}</h2>
                            <ol className="kp-timeline">
                              {group.items.map(({ item, leaving }) => (
                                <li key={idOf(item)} className="kp-timeline__item" {...rowMark(idOf(item), leaving)}>
                                  {item.type === 'change' ? (
                                    <ChangeRow item={item} change={changeById.get(item.ref)} now={now} />
                                  ) : item.type === 'finding' ? (
                                    <FindingRow item={item} now={now} />
                                  ) : item.type === 'incident' ? (
                                    <IncidentRow item={item} now={now} />
                                  ) : item.type === 'detection' ? (
                                    <DetectionRow item={item} now={now} />
                                  ) : item.type === 'remediation' && item.ref.startsWith('fx_') ? (
                                    <FixRow item={item} now={now} />
                                  ) : item.type === 'remediation' ? (
                                    <RemediationRow item={item} now={now} />
                                  ) : item.type === 'step' ? (
                                    <StepRow item={item} now={now} />
                                  ) : item.type === 'event' ? (
                                    <EventRow item={item} event={eventById.get(item.ref)} now={now} />
                                  ) : (
                                    <p>{item.title}</p>
                                  )}
                                </li>
                              ))}
                            </ol>
                          </section>
                        ))
                      )
                    }
                  </LiveList>
                  {timeline.hasNextPage ? (
                    <Button
                      kind="tertiary"
                      size="md"
                      onClick={() => void timeline.fetchNextPage()}
                      disabled={timeline.isFetchingNextPage}
                    >
                      {timeline.isFetchingNextPage ? 'Loading…' : 'Load older items'}
                    </Button>
                  ) : null}
                </>
              ) : null}
            </Loads>
          </>
        )}
      </Column>
    </Grid>
  );
}
