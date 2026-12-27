/**
 * Carbon Charts options for the time-series line chart. Imported only by ChartCanvas, the lazy
 * chunk, so the charting library stays out of the main bundle.
 *
 * Theme comes from ThemeProvider (`g100` or `g10`), series colours from palette.ts through
 * `color.scale`, values from src/lib/seriesFormat.ts. No hex values here: the one marker colour
 * is the palette's context colour, passed in.
 */
import { ScaleTypes, ToolbarControlTypes, TruncationTypes, type LineChartOptions } from '@carbon/charts';

import { formatTimestamp } from '../../lib/format';
import { formatSeriesValue, unitAxisTitle } from '../../lib/seriesFormat';
import type { CarbonThemeName } from '../../theme/tokens';
import { byteTicks, timeSpan, timeTickLabels, timeTicks } from './chartAxis';
import type { DetectionMarker } from './detectionMarkers';
import type { ChartSeries, Interval } from './seriesModel';

export interface ChartDatum {
  group: string;
  date: Date;
  value: number;
}

export interface CanvasOptionsInput {
  series: readonly ChartSeries[];
  unit: string;
  theme: CarbonThemeName;
  /** Series name → colour, from palette.ts. */
  colors: Record<string, string>;
  /** Palette context colour, used for the upgrade-window markers. */
  markerColor: string;
  /** CSS height, `'260px'`. */
  height: string;
  /** Fixed value-axis domain, `[0, 1]` for success ratios. */
  domain?: readonly [number, number];
  /** Upgrade-window intervals, drawn as labelled vertical lines. */
  markers?: readonly Interval[];
  /** Detections, drawn as vertical lines coloured by risk band (palette.ts riskColors). */
  detections?: readonly DetectionMarker[];
  /** Risk band → colour, from palette.ts. */
  bandColors?: Readonly<Record<'low' | 'investigate' | 'high', string>>;
  /** A small multiple: no toolbar, no legend (its caption names the series). */
  compact?: boolean;
  /**
   * Rollout steps, drawn as labelled vertical lines: context colour (`markerColor`), the active
   * step in `accentColor` (docs/specs/ui-design.md, "Charts", cohort chart).
   */
  steps?: readonly StepMarker[];
  /** --kp-accent for the theme, from tokens.ts: the active step's line. */
  accentColor?: string;
  /** Labelled horizontal context lines, such as the risk thresholds (in `markerColor`). */
  valueThresholds?: readonly ValueThreshold[];
  /** Draw the first series as a filled area (risk over time) rather than a line. */
  area?: boolean;
}

/** A rollout step's start, as a vertical line on a time chart. */
export interface StepMarker {
  id: string;
  ts: Date;
  /** "Drain worker-2". */
  label: string;
  /** The current step: drawn in --kp-accent. */
  active: boolean;
}

/** A horizontal line at a value, such as the `investigate` threshold. */
export interface ValueThreshold {
  value: number;
  label: string;
}

export function buildChartData(series: readonly ChartSeries[]): ChartDatum[] {
  return series.flatMap((s) => s.points.map((p) => ({ group: s.name, date: p.date, value: p.value })));
}

/** At most this many markers, so a long window with many flaps stays readable. */
const MAX_MARKED_INTERVALS = 3;

function markerThresholds(markers: readonly Interval[], color: string) {
  return markers.slice(-MAX_MARKED_INTERVALS).flatMap((m) => [
    { value: m.start, label: 'Upgrade window starts', fillColor: color, valueFormatter: formatTime },
    ...(m.ongoing ? [] : [{ value: m.end, label: 'Upgrade window ends', fillColor: color, valueFormatter: formatTime }]),
  ]);
}

function detectionThresholds(markers: readonly DetectionMarker[], colors: NonNullable<CanvasOptionsInput['bandColors']>) {
  return markers.map((m) => ({
    value: m.ts,
    label: m.label,
    fillColor: colors[m.band],
    // Shown in the threshold's tooltip: the detector's explanation and the time.
    valueFormatter: () => `${m.detail} (${formatTime(m.ts)})`,
  }));
}

function stepThresholds(steps: readonly StepMarker[], color: string, accent: string) {
  return steps.map((s) => ({
    value: s.ts,
    label: s.active ? `${s.label} (current step)` : s.label,
    fillColor: s.active ? accent : color,
    valueFormatter: formatTime,
  }));
}

function formatTime(value: Date | number): string {
  return new Date(value).toISOString().slice(11, 19) + ' UTC';
}

/**
 * The time axis: the samples edge to edge (the library would add half an hour on both sides of an
 * hour of data), ticks at round UTC times, and markers only where the axis reaches.
 */
function timeAxis(input: CanvasOptionsInput) {
  const thresholds = [
    ...(input.markers?.length ? markerThresholds(input.markers, input.markerColor) : []),
    ...(input.steps?.length ? stepThresholds(input.steps, input.markerColor, input.accentColor ?? input.markerColor) : []),
    ...(input.detections?.length && input.bandColors ? detectionThresholds(input.detections, input.bandColors) : []),
  ];
  const span = timeSpan(
    input.series.flatMap((s) => s.points.map((p) => p.date)),
    { keep: (input.steps ?? []).map((s) => s.ts), near: thresholds.map((t) => t.value) },
  );
  const ticks = span ? timeTicks(span, input.compact ? 4 : 6) : [];
  const labels = timeTickLabels(ticks);
  const label = new Map(ticks.map((tick, i) => [tick.getTime(), labels[i] as string]));
  const shown = span ? thresholds.filter((t) => t.value >= span[0] && t.value <= span[1]) : thresholds;
  return {
    mapsTo: 'date',
    scaleType: ScaleTypes.TIME,
    title: input.compact ? undefined : 'Time (UTC)',
    ...(span ? { domain: [...span] } : {}),
    ticks: {
      ...(ticks.length > 0 ? { values: ticks } : {}),
      formatter: (tick: number | Date) => label.get(new Date(tick).getTime()) ?? formatTime(tick),
    },
    ...(shown.length > 0 ? { thresholds: shown } : {}),
  };
}

export function buildChartOptions(input: CanvasOptionsInput): LineChartOptions {
  const { unit, compact = false } = input;
  const maxPoints = Math.max(0, ...input.series.map((s) => s.points.length));
  // The library pads the axis by a tenth above the highest value.
  const highest = 1.1 * Math.max(0, ...input.series.flatMap((s) => s.points.map((p) => p.value)));
  const valueThresholds = (input.valueThresholds ?? []).map((t) => ({
    value: t.value,
    label: t.label,
    fillColor: input.markerColor,
    valueFormatter: (value: number) => formatSeriesValue(Number(value), unit),
  }));
  return {
    theme: input.theme,
    height: input.height,
    animations: false,
    resizable: true,
    timeScale: { addSpaceOnEdges: 0 },
    grid: { x: { alignWithAxisTicks: true }, y: { alignWithAxisTicks: true } },
    axes: {
      bottom: timeAxis(input),
      left: {
        mapsTo: 'value',
        scaleType: ScaleTypes.LINEAR,
        title: compact ? undefined : unitAxisTitle(unit),
        ...(input.domain ? { domain: [...input.domain] } : {}),
        ...(valueThresholds.length > 0 ? { thresholds: valueThresholds } : {}),
        ticks: {
          ...(unit === 'bytes' ? { values: byteTicks(highest, compact ? 3 : 5) } : {}),
          formatter: (tick: number | Date) => formatSeriesValue(Number(tick), unit),
        },
      },
    },
    color: { scale: input.colors },
    // Node names share a long prefix (kubepulse-default-…), so a long legend label keeps its end,
    // where the names differ, rather than Carbon's default end truncation ("kubepulse-defa...").
    legend: { enabled: !compact, truncation: { type: TruncationTypes.FRONT_LINE, threshold: 24, numCharacter: 20 } },
    // Lines only: per-point markers are hundreds of SVG nodes. A lone sample can't draw a line, so it keeps its dot.
    points: { enabled: maxPoints <= 1 },
    // Asked for the point's time as well as its value: the time is a Date.
    tooltip: {
      valueFormatter: (value: number | Date) =>
        value instanceof Date ? (formatTimestamp(value.toISOString()) ?? '') : formatSeriesValue(Number(value), unit),
    },
    toolbar: {
      enabled: !compact,
      numberOfIcons: 2,
      controls: [{ type: ToolbarControlTypes.EXPORT_CSV }, { type: ToolbarControlTypes.EXPORT_PNG }],
    },
    data: { loading: false },
  };
}
