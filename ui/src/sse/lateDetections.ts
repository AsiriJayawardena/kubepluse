/**
 * Late detections arrive together, after the metrics store comes back (data-formats section 5,
 * "Late windows"). One notification covers a burst instead of one per detection: events with
 * `late: true` are collected until none has arrived for `quietMs`, then summarised once.
 */
import type { NotifyInput } from '../components/feedback';
import type { StreamEvent } from './stream';

export const LATE_GROUP_QUIET_MS = 3_000;

function clock(ms: number): string {
  return new Date(ms).toISOString().slice(11, 16);
}

/** `6 detections for 10:52-10:57 arrived late ...`; one clock time when the windows share a minute. */
export function lateGroupNotification(windows: readonly number[]): NotifyInput {
  const n = windows.length;
  const first = Math.min(...windows);
  const last = Math.max(...windows);
  const span = clock(first) === clock(last) ? clock(first) : `${clock(first)}\u2013${clock(last)}`;
  return {
    kind: 'info',
    surface: 'toast',
    title: `${n} ${n === 1 ? 'detection' : 'detections'} for ${span} UTC arrived late`,
    body: 'The metrics store was unreachable, so these windows were scored once it came back. They stay at their own times.',
    link: { to: '/detections', label: 'View detections' },
    about: { topic: 'detection' },
  };
}

export interface LateDetectionGrouper {
  /** Feeds every stream event; only `detection.created` with `late: true` is collected. */
  push(event: StreamEvent): void;
  cancel(): void;
}

export function createLateDetectionGrouper(notify: (n: NotifyInput) => void, quietMs = LATE_GROUP_QUIET_MS): LateDetectionGrouper {
  let windows: number[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;

  function flush() {
    timer = null;
    const batch = windows;
    windows = [];
    if (batch.length > 0) notify(lateGroupNotification(batch));
  }

  return {
    push(event) {
      if (event.type !== 'detection.created') return;
      const d = typeof event.data === 'object' && event.data !== null ? (event.data as Record<string, unknown>) : {};
      if (d.late !== true) return;
      const ts = typeof d.ts === 'string' ? new Date(d.ts).getTime() : NaN;
      if (Number.isNaN(ts)) return;
      windows.push(ts);
      if (timer !== null) clearTimeout(timer);
      timer = setTimeout(flush, quietMs);
    },
    cancel() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      windows = [];
    },
  };
}
