import '@testing-library/jest-dom/vitest';
import { cleanup, configure } from '@testing-library/react';
import { createElement, memo } from 'react';
import { afterEach, vi } from 'vitest';

import { resetAuth } from '../api/auth';
import { installMatchMedia, resetMatchMedia } from './matchMedia';

// findBy*/waitFor give up after 1 s by default. Under the full parallel suite a view can take longer to
// render its fetched data, which made otherwise passing tests flaky (TimelineView passed alone, failed in
// the full run), so allow 5 s. Tests still fail on real misses within the 30 s test timeout (vite.config.ts).
configure({ asyncUtilTimeout: 5000 });

// Carbon Charts draws SVG with measurements jsdom doesn't have, and it is a lazy chunk in the app. Tests
// replace the canvas with a stand-in that exposes what it was given (src/components/charts/ChartCanvas.tsx);
// the real option builder is tested on its own (chartOptions.test.ts).
// The stand-in uses the app's own redraw policy and counts renders (chartRenders), so a test can
// assert that unrelated re-renders never reach the chart.
export const chartRenders = { count: 0 };

vi.mock('../components/charts/ChartCanvas', async () => {
  const { canvasPropsEqual } = await import('../components/charts/canvasEquality');
  const Stub = (props: {
    series: { name: string; points: unknown[] }[];
    unit: string;
    theme: string;
    colors: Record<string, string>;
    domain?: readonly number[];
    markers?: unknown[];
    detections?: { id: string; band: string; label: string; detail: string }[];
    compact?: boolean;
    steps?: { id: string; label: string; active: boolean }[];
    valueThresholds?: { value: number; label: string }[];
    area?: boolean;
  }) => {
    chartRenders.count += 1;
    return createElement('div', {
      'data-testid': 'chart-canvas',
      'data-series': props.series.map((s) => s.name).join('|'),
      'data-points': props.series.map((s) => s.points.length).join('|'),
      'data-unit': props.unit,
      'data-theme': props.theme,
      'data-colors': JSON.stringify(props.colors),
      'data-domain': props.domain?.join(','),
      'data-markers': props.markers?.length ?? 0,
      'data-detections': (props.detections ?? []).map((d) => d.id).join('|'),
      'data-detection-bands': (props.detections ?? []).map((d) => d.band).join('|'),
      'data-compact': String(Boolean(props.compact)),
      'data-steps': (props.steps ?? []).map((s) => s.id).join('|'),
      'data-active-step': (props.steps ?? []).find((s) => s.active)?.id ?? '',
      'data-value-thresholds': (props.valueThresholds ?? []).map((t) => t.value).join('|'),
      'data-area': String(Boolean(props.area)),
    });
  };
  return { default: memo(Stub as never, canvasPropsEqual as never) };
});

// Some test files run in the node environment (the ESLint rule test), where there is no DOM.
const hasDom = typeof window !== 'undefined';

if (hasDom) installMatchMedia();

// jsdom has no ResizeObserver; Carbon's CodeSnippet measures itself with one. Nothing resizes in
// tests, so a no-op observer is enough.
if (hasDom && typeof window.ResizeObserver === 'undefined') {
  window.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

// jsdom has no layout to scroll, only a "not implemented" message: it remembers where it was sent, so a
// test can set a position and read the next one.
function scrollInTests(y: number) {
  Object.defineProperty(window, 'scrollY', { value: y, configurable: true, writable: true });
}
if (hasDom) window.scrollTo = ((_x: number, y: number) => scrollInTests(y)) as typeof window.scrollTo;

afterEach(() => {
  chartRenders.count = 0;
  // The API mock (src/test/api.ts) stubs the global fetch.
  vi.unstubAllGlobals();
  if (!hasDom) return;
  cleanup();
  resetAuth();
  resetMatchMedia();
  scrollInTests(0);
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.documentElement.removeAttribute('data-kp-theme');
  document.documentElement.removeAttribute('style');
  document.title = '';
});
