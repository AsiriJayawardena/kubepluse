/**
 * The Carbon Charts line (or area) chart. Loaded lazily by SeriesPanel (`React.lazy`), so
 * `@carbon/charts` and its CSS are a separate chunk fetched on the first page with a chart.
 */
import '@carbon/charts-react/styles.css';

import { AreaChart, LineChart } from '@carbon/charts-react';
import { memo, useMemo } from 'react';

import { canvasPropsEqual } from './canvasEquality';
import { buildChartData, buildChartOptions, type CanvasOptionsInput } from './chartOptions';

export type ChartCanvasProps = CanvasOptionsInput;

function ChartCanvasImpl({
  series,
  unit,
  theme,
  colors,
  markerColor,
  height,
  domain,
  markers,
  detections,
  bandColors,
  compact,
  steps,
  accentColor,
  valueThresholds,
  area,
}: ChartCanvasProps) {
  const data = useMemo(() => buildChartData(series), [series]);
  // Memoised so a parent re-render (a clock tick, say) doesn't make the chart redraw.
  const options = useMemo(
    () =>
      buildChartOptions({
        series,
        unit,
        theme,
        colors,
        markerColor,
        height,
        domain,
        markers,
        detections,
        bandColors,
        compact,
        steps,
        accentColor,
        valueThresholds,
        area,
      }),
    [series, unit, theme, colors, markerColor, height, domain, markers, detections, bandColors, compact, steps, accentColor, valueThresholds, area],
  );
  return <div className="kp-appears">{area ? <AreaChart data={data} options={options} /> : <LineChart data={data} options={options} />}</div>;
}

/** Re-renders only when what it draws changes (canvasEquality.ts): a redraw rebuilds the whole SVG. */
const ChartCanvas = memo(ChartCanvasImpl, canvasPropsEqual);
export default ChartCanvas;
