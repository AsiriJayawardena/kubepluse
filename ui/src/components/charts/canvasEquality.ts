import type { CanvasOptionsInput } from './chartOptions';

const sameColors = (a: Record<string, string>, b: Record<string, string>) => {
  const ka = Object.keys(a);
  return ka.length === Object.keys(b).length && ka.every((k) => a[k] === b[k]);
};
const sameDomain = (a?: readonly number[], b?: readonly number[]) => a === b || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);

/**
 * When the chart canvas may skip a render. Carbon Charts redraws the whole SVG whenever it gets new
 * `data` or `options`, so this is the redraw policy: `series` and `markers` by reference (callers
 * memoize them on the query data), colours and domain by value (callers may pass fresh literals).
 */
export function canvasPropsEqual(a: CanvasOptionsInput, b: CanvasOptionsInput): boolean {
  return (
    a.series === b.series &&
    a.markers === b.markers &&
    a.detections === b.detections &&
    a.bandColors === b.bandColors &&
    a.unit === b.unit &&
    a.theme === b.theme &&
    a.height === b.height &&
    a.compact === b.compact &&
    a.markerColor === b.markerColor &&
    sameDomain(a.domain, b.domain) &&
    sameColors(a.colors, b.colors)
  );
}
