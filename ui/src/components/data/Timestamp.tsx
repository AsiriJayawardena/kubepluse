import { formatRelative, formatTimestamp } from '../../lib/format';
import { NotReported } from './states';

export interface TimestampProps {
  iso: string | null | undefined;
  /** Show "3 min ago" (with the UTC time as a tooltip) instead of the UTC time. */
  relativeTo?: number;
  /** Text when the value is missing. */
  missing?: string;
}

/** A `<time>` element in UTC, or relative to `relativeTo`. */
export function Timestamp({ iso, relativeTo, missing }: TimestampProps) {
  const absolute = formatTimestamp(iso);
  if (!iso || !absolute) return <NotReported>{missing}</NotReported>;
  if (relativeTo !== undefined) {
    return (
      <time dateTime={iso} title={absolute}>
        {formatRelative(iso, relativeTo)}
      </time>
    );
  }
  return <time dateTime={iso}>{absolute}</time>;
}
