import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { createElement } from 'react';
import { afterEach, vi } from 'vitest';

import { resetAuth } from '../api/auth';
import { installMatchMedia, resetMatchMedia } from './matchMedia';

// Carbon Charts draws SVG with measurements jsdom doesn't have, and it is a lazy chunk in the app. Tests
// replace the canvas with a stand-in that exposes what it was given (src/components/charts/ChartCanvas.tsx);
// the real option builder is tested on its own (chartOptions.test.ts).
vi.mock('../components/charts/ChartCanvas', () => ({
  default: (props: {
    series: { name: string; points: unknown[] }[];
    unit: string;
    theme: string;
    colors: Record<string, string>;
    domain?: readonly number[];
    markers?: unknown[];
    compact?: boolean;
  }) =>
    createElement('div', {
      'data-testid': 'chart-canvas',
      'data-series': props.series.map((s) => s.name).join('|'),
      'data-points': props.series.map((s) => s.points.length).join('|'),
      'data-unit': props.unit,
      'data-theme': props.theme,
      'data-colors': JSON.stringify(props.colors),
      'data-domain': props.domain?.join(','),
      'data-markers': props.markers?.length ?? 0,
      'data-compact': String(Boolean(props.compact)),
    }),
}));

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

afterEach(() => {
  // The API mock (src/test/api.ts) stubs the global fetch.
  vi.unstubAllGlobals();
  if (!hasDom) return;
  cleanup();
  resetAuth();
  resetMatchMedia();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.documentElement.removeAttribute('data-kp-theme');
  document.documentElement.removeAttribute('style');
  document.title = '';
});
