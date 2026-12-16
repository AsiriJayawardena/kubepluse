/**
 * Carbon's breakpoints for code that needs them at runtime (docs/specs/ui-design.md, "Layout").
 * The widths come from @carbon/layout, the same tokens the Sass `breakpoint()` mixins use, so JS
 * and CSS switch at the same widths: sm below 42rem (672 px), md from 42rem, lg from 66rem (1056 px).
 */
import { breakpoints } from '@carbon/layout';
import { useSyncExternalStore } from 'react';

export type Breakpoint = 'sm' | 'md' | 'lg';

/** `(min-width: 42rem)` for md, `(min-width: 66rem)` for lg. */
export const MEDIA_MD = `(min-width: ${breakpoints.md.width})`;
export const MEDIA_LG = `(min-width: ${breakpoints.lg.width})`;

function matches(query: string): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(query).matches;
}

/** The current breakpoint. Without matchMedia (no DOM), lg: the layout the app is designed for. */
export function currentBreakpoint(): Breakpoint {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'lg';
  if (matches(MEDIA_LG)) return 'lg';
  if (matches(MEDIA_MD)) return 'md';
  return 'sm';
}

function subscribe(onChange: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const lists = [window.matchMedia(MEDIA_MD), window.matchMedia(MEDIA_LG)];
  for (const list of lists) list.addEventListener('change', onChange);
  return () => {
    for (const list of lists) list.removeEventListener('change', onChange);
  };
}

/** The current Carbon breakpoint, updated when the viewport crosses md or lg. */
export function useBreakpoint(): Breakpoint {
  return useSyncExternalStore(subscribe, currentBreakpoint, () => 'lg');
}
