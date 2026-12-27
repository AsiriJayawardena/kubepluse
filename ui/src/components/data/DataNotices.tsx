import { describeError } from '../../api/client';
import { formatTimestamp } from '../../lib/format';
import { useLiveStatus } from '../../sse/live';
import { Notice } from '../feedback';

/** The parts of a TanStack query result the notices need (works for list and infinite queries). */
export interface QueryLike {
  data: unknown;
  error: unknown;
  isError: boolean;
  dataUpdatedAt: number;
  /** Given by every TanStack query; without it the notice has no "Try again". */
  refetch?: () => unknown;
  isFetching?: boolean;
}

export interface DataNoticesProps {
  query: QueryLike;
  /** What the query loads, for messages: "the node list", "this finding". */
  what: string;
  /** Notice sits on a layer (warning and error use $layer-02). */
  onLayer?: boolean;
}

/**
 * Error and stale states for a view (dashboard-ui skill, "Data and state"):
 *
 * - error with nothing to show: an error notice;
 * - a refresh failed but earlier data is shown: a stale-data warning with the last update time;
 * - the live stream has been down for over 10 s: a warning that live updates are paused
 *   (docs/specs/ui-design.md, "What raises what").
 *
 * The first two offer "Try again"; the stream reconnects by itself. Loading (skeletons) and empty
 * states are the view's own, since they depend on its layout.
 */
export function DataNotices({ query, what, onLayer }: DataNoticesProps) {
  const live = useLiveStatus();
  const { refetch } = query;
  const retry = refetch
    ? { label: query.isFetching ? 'Trying again…' : 'Try again', onClick: () => void (query.isFetching || refetch()) }
    : undefined;

  if (query.isError && query.data === undefined) {
    return <Notice kind="error" title={`Could not load ${what}`} body={describeError(query.error)} action={retry} onLayer={onLayer} />;
  }
  if (query.data === undefined) return null;

  const updated = formatTimestamp(new Date(query.dataUpdatedAt).toISOString()) ?? 'an earlier refresh';
  if (query.isError) {
    return (
      <Notice
        kind="warning"
        title="Showing stale data"
        body={`Refreshing ${what} failed (${describeError(query.error)}). Last updated ${updated}.`}
        action={retry}
        onLayer={onLayer}
      />
    );
  }
  if (live.status === 'offline') {
    return (
      <Notice
        kind="warning"
        title="Live updates paused"
        body={`The connection to core's event stream is down; KubePulse keeps reconnecting. Showing data from ${updated}.`}
        onLayer={onLayer}
      />
    );
  }
  return null;
}
