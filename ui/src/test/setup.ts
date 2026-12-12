import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

import { installMatchMedia, resetMatchMedia } from './matchMedia';

// Some test files run in the node environment (the ESLint rule test), where there is no DOM.
const hasDom = typeof window !== 'undefined';

if (hasDom) installMatchMedia();

afterEach(() => {
  if (!hasDom) return;
  cleanup();
  resetMatchMedia();
  window.localStorage.clear();
  document.documentElement.removeAttribute('data-kp-theme');
  document.documentElement.removeAttribute('style');
  document.title = '';
});
