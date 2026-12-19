import { Button, Link } from '@carbon/react';
import { Activity, CheckmarkOutline, Edit, EventIncident, Renew, type CarbonIconType } from '@carbon/icons-react';
import { useMemo, useState } from 'react';

import type { IncidentTimelineItem, IncidentTrigger } from '../../api/types';
import { Timestamp } from '../../components/data/Timestamp';
import { EventTrigger } from './EventTrigger';
import { changeAnchor, TRIGGER_KIND_LABEL, triggerText } from './incidentModel';

/** Items shown before "Show all": an incident can carry up to 500 triggers. */
export const TIMELINE_SHOWN = 25;

const KIND: Readonly<Record<Exclude<IncidentTimelineItem['kind'], 'trigger'>, { label: string; icon: CarbonIconType }>> = {
  opened: { label: 'Opened', icon: EventIncident },
  reopened: { label: 'Re-opened', icon: Renew },
  resolved: { label: 'Resolved', icon: CheckmarkOutline },
  change: { label: 'Change', icon: Edit },
};

function ItemBody({ item, trigger, linkedChanges }: { item: IncidentTimelineItem; trigger: IncidentTrigger | undefined; linkedChanges: ReadonlySet<string> }) {
  if (item.kind === 'trigger') {
    return (
      <>
        <span className="kp-timeline__type">
          <Activity size={16} aria-hidden="true" className="kp-timeline__icon" />
          {trigger ? TRIGGER_KIND_LABEL[trigger.kind] : 'Signal'}
        </span>
        {trigger?.kind === 'event' ? (
          <EventTrigger id={trigger.ref} />
        ) : (
          <span className="kp-timeline__title">{trigger ? triggerText(trigger) : item.title}</span>
        )}
      </>
    );
  }
  const { label, icon: Icon } = KIND[item.kind];
  return (
    <>
      <span className="kp-timeline__type">
        <Icon size={16} aria-hidden="true" className="kp-timeline__icon" />
        {label}
      </span>
      {item.kind === 'change' && linkedChanges.has(item.ref) ? (
        <Link href={`#${changeAnchor(item.ref)}`} className="kp-timeline__title">
          {item.title}
        </Link>
      ) : (
        <span className="kp-timeline__title">{item.title}</span>
      )}
    </>
  );
}

/**
 * The incident's own events, oldest first (core's order): opened, re-opened and resolved, one item
 * per trigger in words, and one per linked change, linking to it below. The first
 * TIMELINE_SHOWN items, then "Show all".
 */
export function IncidentTimeline({
  items,
  triggers,
  linkedChanges,
  now,
}: {
  items: readonly IncidentTimelineItem[];
  triggers: readonly IncidentTrigger[];
  /** Ids of the changes listed under Linked changes. */
  linkedChanges: ReadonlySet<string>;
  now: number;
}) {
  const [all, setAll] = useState(false);
  const byRef = useMemo(() => new Map(triggers.map((t) => [t.ref, t])), [triggers]);
  const shown = all ? items : items.slice(0, TIMELINE_SHOWN);

  return (
    <>
      <ol className="kp-timeline kp-incident-timeline" aria-label="Incident timeline">
        {shown.map((item) => (
          <li key={`${item.kind}-${item.ref}-${item.ts}`} className="kp-timeline__item">
            <div className="kp-timeline__head">
              <ItemBody item={item} trigger={item.kind === 'trigger' ? byRef.get(item.ref) : undefined} linkedChanges={linkedChanges} />
            </div>
            <p className="kp-timeline__meta">
              <Timestamp iso={item.ts} /> (<Timestamp iso={item.ts} relativeTo={now} />)
            </p>
          </li>
        ))}
      </ol>
      {items.length > TIMELINE_SHOWN ? (
        <Button kind="ghost" size="sm" onClick={() => setAll((v) => !v)} aria-expanded={all}>
          {all ? `Show the first ${TIMELINE_SHOWN} only` : `Show all ${items.length} items`}
        </Button>
      ) : null}
    </>
  );
}
