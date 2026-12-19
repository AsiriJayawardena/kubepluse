import { describeError, isApiError } from '../../api/client';
import { useEvent } from '../../api/hooks/events';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { eventObjectLabel, eventSentence } from '../events/eventModel';

/**
 * An incident trigger of kind `event`, read through `GET /events/{ref}`: "‹reason› (n times), ‹note›"
 * with the Event's type, object and first and last seen. Retention can remove the Event while the
 * incident lives on, so a 404 is a plain sentence, not an error; the incident stays usable.
 */
export function EventTrigger({ id }: { id: string }) {
  const query = useEvent(id);

  if (query.data) {
    const event = query.data;
    return (
      <span className="kp-event-trigger">
        <span className="kp-timeline__title">{eventSentence(event)}</span>
        <span className="kp-muted kp-event-trigger__meta">
          {event.type} · <Mono>{eventObjectLabel(event.regarding)}</Mono> · first seen <Timestamp iso={event.first_seen} />, last seen{' '}
          <Timestamp iso={event.ts} />
          {event.reporting_controller ? ` · reported by ${event.reporting_controller}` : ''}
        </span>
      </span>
    );
  }
  if (query.isError) {
    return isApiError(query.error) && query.error.notFound ? (
      <span className="kp-timeline__title kp-muted">
        Event <Mono>{id}</Mono>: no longer stored (removed by retention)
      </span>
    ) : (
      <span className="kp-timeline__title">
        Event <Mono>{id}</Mono>: could not load this Event ({describeError(query.error)})
      </span>
    );
  }
  return (
    <span className="kp-timeline__title kp-muted">
      Event <Mono>{id}</Mono>
    </span>
  );
}
