import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { NotifyInput } from '../components/feedback';
import { createNewFindingGrouper, FINDING_GROUP_QUIET_MS } from './newFindings';

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function setup() {
  const raised: NotifyInput[] = [];
  const grouper = createNewFindingGrouper((n) => raised.push(n));
  let id = 0;
  const finding = (severity: string, extra: object = {}) =>
    grouper.push({ id: null, type: 'finding.created', data: { id: `f_${++id}`, kb_id: 'K8S-1', severity, object: '/Node//cp-1', assessment_id: 'a_1', ...extra } });
  const finished = (extra: object = {}) =>
    grouper.push({
      id: null,
      type: 'assessment.updated',
      data: { id: 'a_1', phase: 'Completed', summary: { critical: 1, high: 2, medium: 4, low: 0, info: 0 }, ...extra },
    });
  return { raised, grouper, finding, finished };
}

describe('new critical and high findings', () => {
  it('join the toast of the assessment that found them, which takes their kind', () => {
    const { raised, finding, finished } = setup();
    expect(finding('high')).toBe(true);
    expect(finding('critical')).toBe(true);
    expect(finished()).toBe(true);
    vi.advanceTimersByTime(FINDING_GROUP_QUIET_MS * 2);

    expect(raised).toEqual([
      {
        kind: 'error',
        surface: 'toast',
        title: 'Upgrade assessment finished',
        body: '7 findings: 1 critical, 2 high, 4 medium. New: 1 critical, 1 high.',
        link: { to: '/readiness?assessment=a_1', label: 'View findings' },
        quietOn: '/readiness',
        about: { topic: 'finding' },
      },
    ]);
  });

  it('get one toast of their own when no assessment ends soon after', () => {
    const { raised, finding, finished } = setup();
    finding('high');
    vi.advanceTimersByTime(FINDING_GROUP_QUIET_MS - 1);
    finding('high');
    // Another assessment's end, or its failure, is not theirs.
    expect(finished({ id: 'a_2' })).toBe(false);
    expect(finished({ phase: 'Failed' })).toBe(false);
    vi.advanceTimersByTime(FINDING_GROUP_QUIET_MS);

    expect(raised).toHaveLength(1);
    expect(raised[0]).toMatchObject({ kind: 'warning', surface: 'toast', title: '2 new critical or high findings', body: '2 high.', link: { to: '/findings' } });
  });

  it('one alone names its object and links to it', () => {
    const { raised, finding } = setup();
    finding('critical');
    vi.advanceTimersByTime(FINDING_GROUP_QUIET_MS);
    expect(raised[0]).toMatchObject({
      kind: 'error',
      title: 'New critical finding on Node cp-1',
      link: { to: '/findings/f_1', label: 'View finding' },
      quietOn: '/findings/f_1',
      about: { topic: 'finding', id: 'f_1' },
    });
  });

  it('leaves every other event to the rules, and stops when the stream stops', () => {
    const { raised, grouper, finding, finished } = setup();
    expect(finding('medium')).toBe(false);
    expect(finished()).toBe(false);
    expect(grouper.push({ id: null, type: 'finding.created', data: 'junk' })).toBe(false);
    finding('critical');
    grouper.cancel();
    vi.advanceTimersByTime(FINDING_GROUP_QUIET_MS * 2);
    expect(raised).toHaveLength(0);
  });
});
