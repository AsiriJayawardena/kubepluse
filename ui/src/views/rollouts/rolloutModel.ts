/**
 * Pure helpers for the rollout views (docs/specs/api.md "Rollouts", docs/specs/ui-design.md
 * "Presenting data"): labels, the recommendation and its hysteresis, phases, durations, the step
 * timeline's rows and the cohort chart's series and step markers.
 */
import type { Detection } from '../../api/detections';
import type {
  CohortSeries,
  Rollout,
  RolloutAction,
  RolloutDetail,
  RolloutKind,
  RolloutRecommendation,
  RolloutStep,
  RolloutStepKind,
} from '../../api/types';
import type { StepMarker } from '../../components/charts/chartOptions';
import type { ChartSeries } from '../../components/charts/seriesModel';
import { toChartPoints } from '../../components/charts/seriesModel';
import type { StateKind } from '../../components/status/StateLabel';
import { formatRisk } from '../../lib/risk';
import { COHORT_LABEL } from '../../theme/palette';

export const STEP_KIND_LABEL: Readonly<Record<RolloutStepKind, string>> = {
  cp_upgrade: 'Control plane upgrade',
  node_cordon: 'Cordon',
  node_drain: 'Drain',
  node_upgrade: 'Upgrade',
  node_uncordon: 'Uncordon',
  node_replace: 'Replace',
};

export const ROLLOUT_KIND_LABEL: Readonly<Record<RolloutKind, string>> = {
  kubeadm: 'kubeadm',
  'managed-nodepool': 'Managed node pool',
  'cluster-api': 'Cluster API',
  manual: 'Manual',
};

export const ORIGIN_LABEL: Readonly<Record<Rollout['origin'], string>> = {
  auto: 'Detected automatically',
  user: 'Created by a person',
};

/** The default feature of the cohort chart: pod-to-pod probe success (the S1 signal). */
export const DEFAULT_COHORT_FEATURE = 'probe_success:cross_node_pod';

// ------------------------------------------------------------------ recommendation

export const ACTION_STATE: Readonly<Record<RolloutAction, { state: StateKind; label: string }>> = {
  continue: { state: 'ok', label: 'Continue' },
  investigate: { state: 'investigate', label: 'Investigate' },
  pause: { state: 'pause', label: 'Pause rollout' },
};

const LEVEL: Readonly<Record<RolloutAction, number>> = { continue: 0, investigate: 1, pause: 2 };

/**
 * `clearing`: this window alone gives a lower level than the action, which holds until enough
 * windows are below it (`action: pause` with `state: continue` is a pause clearing). `rising`: this
 * window gives a higher level, which the action takes once enough windows reach it.
 */
export type HysteresisTrend = 'steady' | 'clearing' | 'rising';

export function hysteresisTrend(rec: Pick<RolloutRecommendation, 'action' | 'hysteresis'>): HysteresisTrend {
  const action = LEVEL[rec.action];
  const state = LEVEL[rec.hysteresis.state];
  if (state < action) return 'clearing';
  if (state > action) return 'rising';
  return 'steady';
}

export interface RecommendationView {
  state: StateKind;
  /** "Pause rollout · 0.86", "Pause rollout · 0.12, clearing", "Not evaluated". */
  label: string;
  trend: HysteresisTrend;
  /** A sentence for the trend; null when steady or not evaluated. */
  trendText: string | null;
}

/** A recommendation as a state label. Null (no scored window yet) is "Not evaluated", never Continue. */
export function recommendationView(rec: RolloutRecommendation | null | undefined): RecommendationView {
  if (!rec) return { state: 'unknown', label: 'Not evaluated', trend: 'steady', trendText: null };
  const action = ACTION_STATE[rec.action];
  const trend = hysteresisTrend(rec);
  const level = ACTION_STATE[rec.hysteresis.state].label;
  const trendText =
    trend === 'clearing'
      ? `Clearing: this window alone gives ${level}. The recommendation stays ${action.label} until enough windows in a row are below it.`
      : trend === 'rising'
        ? `Rising: this window alone gives ${level}. The recommendation changes once enough windows in a row reach it.`
        : null;
  return {
    state: action.state,
    label: `${action.label} · ${formatRisk(rec.risk)}${trend === 'steady' ? '' : `, ${trend}`}`,
    trend,
    trendText,
  };
}

// ------------------------------------------------------------------ phase, versions, durations

/** Why a rollout was aborted; a `Record` over the generated enum, so a new value fails to compile. */
export type RolloutReason = NonNullable<Rollout['reason']>;

export const REASON_TEXT: Readonly<Record<RolloutReason, string>> = {
  Superseded: 'A newer rollout took over: core watches one rollout at a time.',
  MonitorDeleted: 'Its RolloutMonitor was deleted.',
};

const ABORTED_LABEL: Readonly<Record<RolloutReason, string>> = {
  Superseded: 'Aborted: superseded',
  MonitorDeleted: 'Aborted: monitor deleted',
};

export function phaseView(rollout: Pick<Rollout, 'phase' | 'reason'>): { state: StateKind; label: string } {
  switch (rollout.phase) {
    case 'Watching':
      return { state: 'progress', label: 'Watching' };
    case 'Completed':
      return { state: 'ok', label: 'Completed' };
    case 'Aborted':
      return {
        state: 'unknown',
        label: rollout.reason ? ABORTED_LABEL[rollout.reason] : 'Aborted',
      };
  }
}

/** "1.23 to 1.24"; the target is "" until core knows it. */
export function versionsText(rollout: Pick<Rollout, 'from_version' | 'to_version'>): string {
  const from = rollout.from_version;
  const to = rollout.to_version;
  if (from && to) return `${from} to ${to}`;
  if (to) return `to ${to}`;
  if (from) return `from ${from}, target not known yet`;
  return 'versions not known yet';
}

/** `45 s`, `12 min`, `1 h 25 min`, `2 d 3 h`. */
export function formatSpan(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3_600) return `${Math.floor(s / 60)} min`;
  if (s < 86_400) {
    const minutes = Math.floor((s % 3_600) / 60);
    return `${Math.floor(s / 3_600)} h${minutes ? ` ${minutes} min` : ''}`;
  }
  const hours = Math.floor((s % 86_400) / 3_600);
  return `${Math.floor(s / 86_400)} d${hours ? ` ${hours} h` : ''}`;
}

/** How long the rollout ran, or has run so far. */
export function rolloutDuration(rollout: Pick<Rollout, 'started_at' | 'ended_at'>, nowMs: number): string | null {
  const start = Date.parse(rollout.started_at);
  const end = rollout.ended_at ? Date.parse(rollout.ended_at) : nowMs;
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
  return formatSpan((end - start) / 1_000);
}

/** "Drain worker-2". */
export function stepLabel(step: Pick<RolloutStep, 'kind' | 'node'>): string {
  return `${STEP_KIND_LABEL[step.kind]} ${step.node}`;
}

/** `13:05 UTC`, `13:05:12 UTC` when seconds matter. */
export function clockTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const hms = date.toISOString().slice(11, 19);
  return `${hms.endsWith(':00') ? hms.slice(0, 5) : hms} UTC`;
}

// ------------------------------------------------------------------ step timeline

export interface TimelineStep {
  step: RolloutStep;
  /** The rollout's current step, still going on: drawn in --kp-accent. */
  active: boolean;
  /** Still going on (no `ts_end`) while the rollout is watched. */
  open: boolean;
  /** Position on the track, in percent of the span. */
  offset: number;
  width: number;
  /** Seconds, to the end or (open) to the span's end. */
  seconds: number;
  /** Lane on the node's track: one per step kind, so overlapping steps (cordon spans drain) don't hide each other. */
  lane: number;
}

export interface TimelineRow {
  node: string;
  cohort: 'upgraded' | 'pending' | null;
  steps: TimelineStep[];
  lanes: number;
  /** The row holds the rollout's current step. */
  current: boolean;
}

export interface StepTimeline {
  /** ms since the epoch. */
  from: number;
  to: number;
  rows: TimelineRow[];
}

const KIND_ORDER: readonly RolloutStepKind[] = ['cp_upgrade', 'node_replace', 'node_cordon', 'node_drain', 'node_upgrade', 'node_uncordon'];

/**
 * One row per node: nodes with steps in the order of their first step, then cohort members with no
 * step yet (pending nodes, "Not started"). Steps are placed on the span from the rollout's start (or
 * an earlier step) to its end, or now while it is watched.
 */
export function stepTimeline(detail: Pick<RolloutDetail, 'started_at' | 'ended_at' | 'phase' | 'current_step' | 'context'>, nowMs: number): StepTimeline {
  const watching = detail.phase === 'Watching';
  const steps = detail.context.steps;
  const starts = steps.map((s) => Date.parse(s.ts_start)).filter(Number.isFinite);
  const ends = steps.flatMap((s) => (s.ts_end ? [Date.parse(s.ts_end)] : [])).filter(Number.isFinite);
  const started = Date.parse(detail.started_at);
  const from = Math.min(...[started, ...starts].filter(Number.isFinite));
  const endedAt = detail.ended_at ? Date.parse(detail.ended_at) : Number.NaN;
  const to = Math.max(...[Number.isFinite(endedAt) ? endedAt : nowMs, ...starts, ...ends].filter(Number.isFinite));
  const span = Math.max(1, to - from);
  const upgraded = new Set(detail.context.cohorts.upgraded);
  const pending = new Set(detail.context.cohorts.pending);
  const cohortOf = (node: string): TimelineRow['cohort'] => (upgraded.has(node) ? 'upgraded' : pending.has(node) ? 'pending' : null);
  const currentId = detail.current_step?.id ?? null;

  const byNode = new Map<string, RolloutStep[]>();
  for (const step of [...steps].sort((a, b) => a.ts_start.localeCompare(b.ts_start))) {
    const list = byNode.get(step.node) ?? [];
    list.push(step);
    byNode.set(step.node, list);
  }

  const rows: TimelineRow[] = [...byNode.entries()].map(([node, list]) => {
    const kinds = KIND_ORDER.filter((k) => list.some((s) => s.kind === k));
    const placed = list.map((step): TimelineStep => {
      const start = Date.parse(step.ts_start);
      const open = !step.ts_end && watching;
      const end = step.ts_end ? Date.parse(step.ts_end) : open ? to : start;
      return {
        step,
        open,
        active: open && step.id === currentId,
        offset: ((start - from) / span) * 100,
        width: (Math.max(0, end - start) / span) * 100,
        seconds: Math.max(0, end - start) / 1_000,
        lane: kinds.indexOf(step.kind),
      };
    });
    return { node, cohort: cohortOf(node), steps: placed, lanes: kinds.length, current: placed.some((s) => s.active) };
  });

  const withSteps = new Set(byNode.keys());
  const idle = [...detail.context.cohorts.upgraded, ...detail.context.cohorts.pending].filter((n) => !withSteps.has(n));
  for (const node of [...new Set(idle)]) rows.push({ node, cohort: cohortOf(node), steps: [], lanes: 0, current: false });

  return { from, to, rows };
}

// ------------------------------------------------------------------ cohort chart

/** Upgraded then pending, as chart series named for the palette (upgraded slot 1, pending context). */
export function cohortChartSeries(data: CohortSeries): ChartSeries[] {
  const out: ChartSeries[] = [];
  for (const cohort of ['upgraded', 'pending'] as const) {
    const found = data.series.find((s) => s.cohort === cohort);
    if (found) out.push({ name: COHORT_LABEL[cohort], points: toChartPoints(found.points) });
  }
  return out;
}

/** At most this many step lines on the chart (ui-design.md, "Charts"). */
export const MAX_STEP_MARKERS = 16;

// When several steps of one node start together (cordon and drain do), the line is named after the
// one that acts first, as step mode names its change points (data-formats §5).
const ACTS_FIRST: readonly RolloutStepKind[] = ['cp_upgrade', 'node_upgrade', 'node_replace', 'node_drain', 'node_cordon', 'node_uncordon'];

/**
 * Step starts as chart markers, inside the data's time range (a marker outside it would stretch the
 * axis). One line per node and start time. The newest MAX_STEP_MARKERS are kept, and the current
 * step always is. Ascending by time.
 */
export function stepMarkers(
  steps: readonly RolloutStep[],
  currentStepId: string | null,
  range: { from: Date; to: Date } | null,
): StepMarker[] {
  if (!range) return [];
  const byStart = new Map<string, { step: RolloutStep; active: boolean }>();
  for (const step of steps) {
    const ts = Date.parse(step.ts_start);
    if (!Number.isFinite(ts) || ts < range.from.getTime() || ts > range.to.getTime()) continue;
    const key = `${step.node}\u0000${ts}`;
    const active = step.id === currentStepId && !step.ts_end;
    const seen = byStart.get(key);
    if (!seen || ACTS_FIRST.indexOf(step.kind) < ACTS_FIRST.indexOf(seen.step.kind)) {
      byStart.set(key, { step, active: active || Boolean(seen?.active) });
    } else if (active) {
      seen.active = true;
    }
  }
  const all = [...byStart.values()]
    .map(({ step, active }) => ({ id: step.id, ts: new Date(step.ts_start), label: stepLabel(step), active }))
    .sort((a, b) => a.ts.getTime() - b.ts.getTime());
  if (all.length <= MAX_STEP_MARKERS) return all;
  const kept = all.slice(-MAX_STEP_MARKERS);
  const active = all.find((m) => m.active);
  if (active && !kept.includes(active)) kept.splice(0, 1, active);
  return kept.sort((a, b) => a.ts.getTime() - b.ts.getTime());
}

/** First and last sample time across the series. */
export function seriesRange(series: readonly ChartSeries[]): { from: Date; to: Date } | null {
  let from = Infinity;
  let to = -Infinity;
  for (const s of series) {
    const first = s.points[0]?.date.getTime();
    const last = s.points.at(-1)?.date.getTime();
    if (first !== undefined) from = Math.min(from, first);
    if (last !== undefined) to = Math.max(to, last);
  }
  return Number.isFinite(from) ? { from: new Date(from), to: new Date(to) } : null;
}

/**
 * The cohort chart's first feature: the catalogue feature of the strongest reason detection's
 * heaviest signal, so the chart opens on what raised the recommendation. Null when none charts.
 */
export function suggestedFeature(reasons: readonly Detection[]): string | null {
  const ranked = [...reasons].sort((a, b) => b.risk - a.risk);
  for (const detection of ranked) {
    const signal = [...detection.contributing_signals]
      .filter((s) => s.series_feature)
      .sort((a, b) => b.weight - a.weight)[0];
    if (signal?.series_feature) return signal.series_feature;
  }
  return null;
}
