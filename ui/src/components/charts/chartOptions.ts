/**
 * Carbon Charts options for the time-series line chart. Imported only by ChartCanvas, the lazy
 * chunk, so the charting library stays out of the main bundle.
 *
 * Theme comes from ThemeProvider (`g100` or `g10`), series colours from palette.ts through
 * `color.scale`, values from src/lib/seriesFormat.ts. No hex values here: the one marker colour
 * is the palette's context colour, passed in.
 */
import { ScaleTypes, ToolbarControlTypes, TruncationTypes, type LineChartOptions } from '@carbon/charts';

import { formatSeriesValue, unitAxisTitle } from '../../lib/seriesFormat';
import type { CarbonThemeName } from '../../theme/tokens';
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

function formatTime(value: Date | number): string {
  return new Date(value).toISOString().slice(11, 19) + ' UTC';
}

export function buildChartOptions(input: CanvasOptionsInput): LineChartOptions {
  const { unit, compact = false } = input;
  const maxPoints = Math.max(0, ...input.series.map((s) => s.points.length));
  const thresholds = [
    ...(input.markers?.length ? markerThresholds(input.markers, input.markerColor) : []),
    ...(input.detections?.length && input.bandColors ? detectionThresholds(input.detections, input.bandColors) : []),
  ];
  return {
    theme: input.theme,
    height: input.height,
    animations: false,
    resizable: true,
    axes: {
      bottom: { mapsTo: 'date', scaleType: ScaleTypes.TIME, ...(thresholds.length > 0 ? { thresholds } : {}) },
      left: {
        mapsTo: 'value',
        scaleType: ScaleTypes.LINEAR,
        title: compact ? undefined : unitAxisTitle(unit),
        ...(input.domain ? { domain: [...input.domain] } : {}),
        ticks: { formatter: (tick: number | Date) => formatSeriesValue(Number(tick), unit) },
      },
    },
    color: { scale: input.colors },
    // Node names share a long prefix (kubepulse-default-…), so a long legend label keeps its end,
    // where the names differ, rather than Carbon's default end truncation ("kubepulse-defa...").
    legend: { enabled: !compact, truncation: { type: TruncationTypes.FRONT_LINE, threshold: 24, numCharacter: 20 } },
    // Lines only: per-point markers are hundreds of SVG nodes. A lone sample can't draw a line, so it keeps its dot.
    points: { enabled: maxPoints <= 1 },
    tooltip: { valueFormatter: (value: number) => formatSeriesValue(Number(value), unit) },
    toolbar: {
      enabled: !compact,
      numberOfIcons: 2,
      controls: [{ type: ToolbarControlTypes.EXPORT_CSV }, { type: ToolbarControlTypes.EXPORT_PNG }],
    },
    data: { loading: false },
  };
}
