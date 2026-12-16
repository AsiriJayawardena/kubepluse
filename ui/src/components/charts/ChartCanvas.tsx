/**
 * The Carbon Charts line chart. Loaded lazily by SeriesPanel (`React.lazy`), so `@carbon/charts`
 * and its CSS are a separate chunk fetched on the first page with a chart.
 */
import '@carbon/charts-react/styles.css';

import { LineChart } from '@carbon/charts-react';
import { useMemo } from 'react';

import { buildChartData, buildChartOptions, type CanvasOptionsInput } from './chartOptions';

export type ChartCanvasProps = CanvasOptionsInput;

export default function ChartCanvas({
  series,
  unit,
  theme,
  colors,
  markerColor,
  height,
  domain,
  markers,
  compact,
}: ChartCanvasProps) {
  const data = useMemo(() => buildChartData(series), [series]);
  // Memoised so a parent re-render (a clock tick, say) doesn't make the chart redraw.
  const options = useMemo(
    () => buildChartOptions({ series, unit, theme, colors, markerColor, height, domain, markers, compact }),
    [series, unit, theme, colors, markerColor, height, domain, markers, compact],
  );
  return <LineChart data={data} options={options} />;
}
