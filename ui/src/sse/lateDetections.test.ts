import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { NotifyInput } from '../components/feedback';
import { createLateDetectionGrouper, LATE_GROUP_QUIET_MS } from './lateDetections';
import { notificationFor } from './rules';
import type { StreamEvent } from './stream';

const created = (ts: string, late: boolean, id = ts): StreamEvent => ({
  type: 'detection.created',
  id,
  data: { id: `d_${id}`, ts, detector: 'rules', entity_kind: 'node', entity: 'worker-1', risk: 0.7, rollout_id: null, late },
});

describe('late detection grouping', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('raises one notification for a burst, naming the windows', () => {
    const notify = vi.fn<(n: NotifyInput) => void>();
    const g = createLateDetectionGrouper(notify);
    for (const m of [52, 53, 54, 55, 56, 57]) {
      g.push(created(`2026-12-15T10:${m}:00Z`, true));
      vi.advanceTimersByTime(200);
    }
    expect(notify).not.toHaveBeenCalled();
    vi.advanceTimersByTime(LATE_GROUP_QUIET_MS);
    expect(notify).toHaveBeenCalledTimes(1);
    expect(notify.mock.calls[0]![0]).toMatchObject({
      kind: 'info',
      surface: 'toast',
      title: '6 detections for 10:52\u201310:57 UTC arrived late',
      link: { to: '/detections' },
    });
    expect(notify.mock.calls[0]![0].body).toContain('metrics store was unreachable');
  });

  it('ignores on-time detections and other events, and raises nothing on its own through rules', () => {
    const notify = vi.fn();
    const g = createLateDetectionGrouper(notify);
    g.push(created('2026-12-15T10:52:00Z', false));
    g.push({ type: 'finding.created', id: '1', data: { late: true } });
    vi.advanceTimersByTime(10_000);
    expect(notify).not.toHaveBeenCalled();
    expect(notificationFor(created('2026-12-15T10:52:00Z', true))).toBeNull();
  });

  it('starts a new group after a pause, and a single one reads in the singular', () => {
    const notify = vi.fn<(n: NotifyInput) => void>();
    const g = createLateDetectionGrouper(notify);
    g.push(created('2026-12-15T10:52:00Z', true));
    vi.advanceTimersByTime(LATE_GROUP_QUIET_MS);
    g.push(created('2026-12-15T11:10:00Z', true));
    vi.advanceTimersByTime(LATE_GROUP_QUIET_MS);
    expect(notify.mock.calls.map((c) => c[0].title)).toEqual([
      '1 detection for 10:52 UTC arrived late',
      '1 detection for 11:10 UTC arrived late',
    ]);
  });

  it('cancel drops a pending group', () => {
    const notify = vi.fn();
    const g = createLateDetectionGrouper(notify);
    g.push(created('2026-12-15T10:52:00Z', true));
    g.cancel();
    vi.advanceTimersByTime(10_000);
    expect(notify).not.toHaveBeenCalled();
  });
});
