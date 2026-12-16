/**
 * The Carbon Charts line chart. Loaded lazily by SeriesPanel (`React.lazy`), so `@carbon/charts`
 * and its CSS are a separate chunk fetched on the first page with a chart.
 */
import '@carbon/charts-react/styles.css';

import { LineChart } from '@carbon/charts-react';
import { memo, useMemo } from 'react';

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

const sameColors = (a: Record<string, string>, b: Record<string, string>) => {
  const ka = Object.keys(a);
  return ka.length === Object.keys(b).length && ka.every((k) => a[k] === b[k]);
};
const sameDomain = (a?: readonly number[], b?: readonly number[]) => a === b || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);

/**
 * Carbon Charts redraws the whole SVG whenever it gets new `data` or `options`, so the canvas
 * re-renders only when what it draws changes: `series` and `markers` by reference (the callers
 * memoize them on the query data), colours and domain by value (callers may pass fresh literals).
 */
const ChartCanvas = memo(
  ChartCanvasImpl,
  (a, b) =>
    a.series === b.series &&
    a.markers === b.markers &&
    a.unit === b.unit &&
    a.theme === b.theme &&
    a.height === b.height &&
    a.compact === b.compact &&
    a.markerColor === b.markerColor &&
    sameDomain(a.domain, b.domain) &&
    sameColors(a.colors, b.colors),
);
export default ChartCanvas;
