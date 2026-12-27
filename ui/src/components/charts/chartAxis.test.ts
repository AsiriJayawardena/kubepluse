import { describe, expect, it } from 'vitest';

import { byteTicks, timeSpan, timeTickLabels, timeTicks, type TimeSpan } from './chartAxis';

const at = (time: string) => new Date(`2026-12-15T${time}Z`);
const span = (from: string, to: string): TimeSpan => [new Date(from), new Date(to)];
const labels = (s: TimeSpan, most?: number) => timeTickLabels(timeTicks(s, most));

describe('timeSpan', () => {
  it('covers the samples edge to edge', () => {
    expect(timeSpan([at('10:05:00'), at('10:00:00'), at('11:00:00')])).toEqual([at('10:00:00'), at('11:00:00')]);
  });

  it('widens for a marker just outside the samples, and leaves out one far away', () => {
    const samples = [at('10:00:00'), at('11:00:00')];
    expect(timeSpan(samples, { near: [at('11:04:00'), at('09:57:00')] })).toEqual([at('09:57:00'), at('11:04:00')]);
    expect(timeSpan(samples, { near: [at('12:00:00'), at('08:00:00')] })).toEqual([at('10:00:00'), at('11:00:00')]);
    expect(timeSpan(samples, { near: [at('10:30:00')] })).toEqual([at('10:00:00'), at('11:00:00')]);
  });

  it('always covers a rollout step, however far from the last sample', () => {
    expect(timeSpan([at('10:00:00'), at('11:00:00')], { keep: [at('12:30:00')] })).toEqual([at('10:00:00'), at('12:30:00')]);
  });

  it('has no span for one sample or none', () => {
    expect(timeSpan([])).toBeNull();
    expect(timeSpan([at('10:00:00'), at('10:00:00')])).toBeNull();
  });
});

describe('timeTicks and timeTickLabels', () => {
  it('gives round UTC times inside the span', () => {
    expect(labels(span('2026-12-15T10:03:20Z', '2026-12-15T11:03:20Z'))).toEqual(['10:10', '10:20', '10:30', '10:40', '10:50', '11:00']);
    expect(labels(span('2026-12-15T10:00:00Z', '2026-12-15T10:15:00Z'))).toEqual(['10:00', '10:05', '10:10', '10:15']);
  });

  it('gives fewer for a small chart', () => {
    expect(labels(span('2026-12-15T10:03:20Z', '2026-12-15T11:03:20Z'), 3)).toEqual(['10:30', '11:00']);
  });

  it('says the day when the ticks cross midnight, once per day', () => {
    expect(labels(span('2026-12-15T21:30:00Z', '2026-12-16T02:30:00Z'))).toEqual(['15 Dec 22:00', '23:00', '16 Dec 00:00', '01:00', '02:00']);
  });

  it('shows seconds only for a very short span, and days for a long one', () => {
    expect(labels(span('2026-12-15T10:00:01Z', '2026-12-15T10:00:21Z'))).toEqual(['10:00:05', '10:00:10', '10:00:15', '10:00:20']);
    expect(labels(span('2026-12-10T10:00:00Z', '2026-12-15T10:00:00Z'))).toEqual(['11 Dec', '12 Dec', '13 Dec', '14 Dec', '15 Dec']);
  });

  it('stays within the number asked for, whatever the span', () => {
    const from = Date.parse('2026-12-15T10:03:20Z');
    for (const seconds of [2, 45, 300, 900, 3_600, 5_400, 21_600, 86_400, 604_800, 2_592_000, 31_536_000]) {
      const ticks = timeTicks([new Date(from), new Date(from + seconds * 1_000)]);
      expect(ticks.length, `${seconds} s`).toBeGreaterThan(0);
      expect(ticks.length, `${seconds} s`).toBeLessThanOrEqual(7);
    }
  });
});

describe('byteTicks', () => {
  const MIB = 1024 ** 2;

  it('steps in powers of two from zero', () => {
    expect(byteTicks(950 * MIB).map((b) => b / MIB)).toEqual([0, 256, 512, 768]);
    expect(byteTicks(3.2 * 1024 * MIB).map((b) => b / MIB)).toEqual([0, 1024, 2048, 3072]);
  });

  it('is only zero when there is nothing to scale', () => {
    expect(byteTicks(0)).toEqual([0]);
    expect(byteTicks(Number.NaN)).toEqual([0]);
  });
});
