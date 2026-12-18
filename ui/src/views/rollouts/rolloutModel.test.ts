import { describe, expect, it } from 'vitest';

import { cohortStep } from '../../api/hooks/rollouts';
import type { RolloutStep } from '../../api/types';
import { MAX_POINTS } from '../../lib/timeWindow';
import {
  cohortDetection,
  cohortSeriesFixture,
  completedRollout,
  podProbeDetection,
  ROLLOUT_STEPS,
  rolloutDetailFixture,
  stepDetection,
  supersededRollout,
  watchingRollout,
} from '../../test/fixtures';
import {
  cohortChartSeries,
  formatSpan,
  hysteresisTrend,
  MAX_STEP_MARKERS,
  phaseView,
  recommendationView,
  seriesRange,
  stepMarkers,
  stepTimeline,
  suggestedFeature,
  versionsText,
} from './rolloutModel';

const pause = watchingRollout.recommendation!;

describe('recommendationView', () => {
  it('shows the action with its risk', () => {
    expect(recommendationView(pause)).toEqual({ state: 'pause', label: 'Pause rollout · 0.86', trend: 'steady', trendText: null });
  });

  it('says "Not evaluated", never Continue, when there is no recommendation yet', () => {
    expect(recommendationView(null)).toMatchObject({ state: 'unknown', label: 'Not evaluated' });
    expect(recommendationView(undefined).label).toBe('Not evaluated');
  });

  it('shows a pause clearing: action pause, but this window alone gives continue', () => {
    const clearing = { ...pause, risk: 0.12, hysteresis: { state: 'continue' as const, since: pause.hysteresis.since } };
    expect(hysteresisTrend(clearing)).toBe('clearing');
    const view = recommendationView(clearing);
    expect(view.state).toBe('pause');
    expect(view.label).toBe('Pause rollout · 0.12, clearing');
    expect(view.trendText).toMatch(/^Clearing: this window alone gives Continue\. The recommendation stays Pause rollout/);
  });

  it('shows a level rising before hysteresis lets the action follow', () => {
    const rising = { ...pause, action: 'continue' as const, risk: 0.83, hysteresis: { state: 'pause' as const, since: null } };
    expect(hysteresisTrend(rising)).toBe('rising');
    expect(recommendationView(rising)).toMatchObject({ state: 'ok', label: 'Continue · 0.83, rising' });
  });
});

describe('phase, versions and durations', () => {
  it('labels each phase with a state shape, and names the abort reason', () => {
    expect(phaseView(watchingRollout)).toEqual({ state: 'progress', label: 'Watching' });
    expect(phaseView(completedRollout)).toEqual({ state: 'ok', label: 'Completed' });
    expect(phaseView(supersededRollout)).toEqual({ state: 'unknown', label: 'Aborted: superseded' });
    expect(phaseView({ phase: 'Aborted', reason: 'MonitorDeleted' }).label).toBe('Aborted: monitor deleted');
  });

  it('writes the versions, saying when the target is not known yet', () => {
    expect(versionsText(watchingRollout)).toBe('1.23 to 1.24');
    expect(versionsText({ from_version: '1.33', to_version: '' })).toBe('from 1.33, target not known yet');
  });

  it('formats spans in two units', () => {
    expect(formatSpan(42)).toBe('42 s');
    expect(formatSpan(12 * 60 + 5)).toBe('12 min');
    expect(formatSpan(85 * 60)).toBe('1 h 25 min');
    expect(formatSpan(2 * 86_400 + 3 * 3_600)).toBe('2 d 3 h');
  });
});

describe('stepTimeline', () => {
  const now = Date.parse('2026-12-15T13:00:00Z');
  const timeline = stepTimeline(rolloutDetailFixture, now);

  it('has one row per node in the order of their first step, then nodes not started', () => {
    expect(timeline.rows.map((r) => r.node)).toEqual(['cp-1', 'worker-1', 'worker-2']);
    const idle = stepTimeline({ ...rolloutDetailFixture, context: { ...rolloutDetailFixture.context, cohorts: { upgraded: ['cp-1', 'worker-1'], pending: ['worker-2', 'worker-3'] } } }, now);
    expect(idle.rows.at(-1)).toMatchObject({ node: 'worker-3', cohort: 'pending', steps: [] });
  });

  it('spans the rollout from its start to now while it is watched, and places steps to scale', () => {
    expect(timeline.from).toBe(Date.parse('2026-12-15T12:08:00Z'));
    expect(timeline.to).toBe(now);
    const cp = timeline.rows[0]!.steps[0]!;
    // 12:10 to 12:16 over 12:08 to 13:00 (52 minutes).
    expect(cp.offset).toBeCloseTo((2 / 52) * 100, 5);
    expect(cp.width).toBeCloseTo((6 / 52) * 100, 5);
  });

  it('gives each step kind of a node its own lane, so the cordon does not hide the drain', () => {
    const worker1 = timeline.rows[1]!;
    expect(worker1.lanes).toBe(4);
    expect(new Set(worker1.steps.map((s) => s.lane)).size).toBe(4);
  });

  it('marks the current step as active and its row as current; open steps run to now', () => {
    const worker2 = timeline.rows[2]!;
    expect(worker2.current).toBe(true);
    const drain = worker2.steps.find((s) => s.step.kind === 'node_drain')!;
    expect(drain).toMatchObject({ active: true, open: true, seconds: 600 });
    expect(worker2.steps.find((s) => s.step.kind === 'node_cordon')).toMatchObject({ active: false, open: true });
    expect(timeline.rows[1]!.current).toBe(false);
  });

  it('draws nothing as active once the rollout ended', () => {
    const ended = stepTimeline({ ...rolloutDetailFixture, phase: 'Completed', ended_at: '2026-12-15T13:00:00Z' }, now);
    expect(ended.rows.some((r) => r.current)).toBe(false);
  });
});

describe('cohort chart', () => {
  const series = cohortChartSeries(cohortSeriesFixture('probe_success:cross_node_pod', 'ratio'));

  it('names the series for the palette, upgraded first', () => {
    expect(series.map((s) => s.name)).toEqual(['Upgraded', 'Pending']);
    expect(series[0]!.points.at(-1)!.value).toBe(0.55);
  });

  it('marks one line per node and start, named after the step that acts first, the current one active', () => {
    const markers = stepMarkers(ROLLOUT_STEPS, 's_2b00000002', seriesRange(series));
    expect(markers.map((m) => m.label)).toEqual([
      'Control plane upgrade cp-1',
      'Drain worker-1',
      'Upgrade worker-1',
      'Uncordon worker-1',
      'Drain worker-2',
    ]);
    expect(markers.filter((m) => m.active).map((m) => m.id)).toEqual(['s_2b00000002']);
  });

  it('leaves out steps outside the data and keeps the current step when capping', () => {
    expect(stepMarkers(ROLLOUT_STEPS, null, { from: new Date('2026-12-15T12:30:00Z'), to: new Date('2026-12-15T13:00:00Z') }).map((m) => m.label)).toEqual([
      'Uncordon worker-1',
      'Drain worker-2',
    ]);
    const many: RolloutStep[] = Array.from({ length: 30 }, (_, i) => ({
      id: `s_${String(i).padStart(10, '0')}`,
      kind: 'node_upgrade',
      node: `n-${i}`,
      ts_start: new Date(Date.parse('2026-12-15T12:00:00Z') + i * 60_000).toISOString(),
      ts_end: i === 0 ? null : new Date(Date.parse('2026-12-15T12:00:30Z') + i * 60_000).toISOString(),
    }));
    const capped = stepMarkers(many, many[0]!.id, { from: new Date('2026-12-15T11:00:00Z'), to: new Date('2026-12-15T14:00:00Z') });
    expect(capped).toHaveLength(MAX_STEP_MARKERS);
    expect(capped[0]).toMatchObject({ id: many[0]!.id, active: true });
    expect(capped.at(-1)!.id).toBe(many[29]!.id);
  });

  it('opens on the strongest reason detection’s charted feature', () => {
    expect(suggestedFeature([stepDetection, cohortDetection])).toBe('probe_success:cross_node_pod');
    expect(suggestedFeature([stepDetection])).toBe('node_cpu');
    expect(suggestedFeature([{ ...podProbeDetection, contributing_signals: [{ ...podProbeDetection.contributing_signals[1]! }] }])).toBeNull();
    expect(suggestedFeature([])).toBeNull();
  });

  it('asks for at most 240 points over the rollout window, reference period included', () => {
    const now = Date.parse('2026-12-15T13:00:00Z');
    // 52 minutes watched plus the 30-minute reference period: 82 minutes, under the 15 s floor's 240 points.
    expect(cohortStep(watchingRollout, now)).toBe(Math.max(15, Math.ceil((82 * 60) / MAX_POINTS)));
    const step = cohortStep(completedRollout, now);
    // 72 minutes long, plus the reference.
    expect(((72 + 30) * 60) / step).toBeLessThanOrEqual(MAX_POINTS);
    // The detail's reference_seconds replaces the 30-minute fallback: 72 + 60 minutes here.
    expect(cohortStep({ ...completedRollout, reference_seconds: 3600 }, now)).toBe(Math.max(15, Math.ceil((132 * 60) / MAX_POINTS)));
    // A long-running rollout never asks for more than 7 days.
    expect(cohortStep({ started_at: '2026-10-01T00:00:00Z', ended_at: null }, now)).toBe(Math.ceil((7 * 86_400) / MAX_POINTS));
  });
});
