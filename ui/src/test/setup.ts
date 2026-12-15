import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

import { installMatchMedia, resetMatchMedia } from './matchMedia';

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
  resetMatchMedia();
  window.localStorage.clear();
  document.documentElement.removeAttribute('data-kp-theme');
  document.documentElement.removeAttribute('style');
  document.title = '';
});
