/**
 * The Carbon Charts line chart. Loaded lazily by SeriesPanel (`React.lazy`), so `@carbon/charts`
 * and its CSS are a separate chunk fetched on the first page with a chart.
 */
import '@carbon/charts-react/styles.css';

import { LineChart } from '@carbon/charts-react';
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
}: ChartCanvasProps) {
  const data = useMemo(() => buildChartData(series), [series]);
  // Memoised so a parent re-render (a clock tick, say) doesn't make the chart redraw.
  const options = useMemo(
    () => buildChartOptions({ series, unit, theme, colors, markerColor, height, domain, markers, detections, bandColors, compact }),
    [series, unit, theme, colors, markerColor, height, domain, markers, detections, bandColors, compact],
  );
  return <LineChart data={data} options={options} />;
}

/** Re-renders only when what it draws changes (canvasEquality.ts): a redraw rebuilds the whole SVG. */
const ChartCanvas = memo(ChartCanvasImpl, canvasPropsEqual);
export default ChartCanvas;
