/**
 * Movements started from script (docs/specs/ui-design.md, "Motion"). Everything goes through `play`,
 * the one place that calls `element.animate`: it does nothing when the reader asked for less motion,
 * when the tab is hidden, or where the browser has no Web Animations.
 */

/** Carbon's motion tokens in milliseconds, by what moves. motion.test.ts compares them with the Sass. */
export const DURATION = {
  /** `$duration-fast-02`: rows. */
  row: 110,
  /** `$duration-moderate-01`: a page, or content after its skeleton. */
  page: 150,
  /** `$duration-moderate-02`: nav, panels, drawers, modals, toasts and a live change on the map. */
  panel: 240,
  /** `$duration-slow-01`: another view of the map. */
  view: 400,
  /** `$duration-slow-02`: the tint of a value that changed. */
  tint: 700,
} as const;

/** Carbon's productive curves. */
export const CURVE = {
  standard: 'cubic-bezier(0.2, 0, 0.38, 0.9)',
  entrance: 'cubic-bezier(0, 0, 0.38, 0.9)',
  exit: 'cubic-bezier(0.2, 0, 1, 0.9)',
} as const;

const REDUCED = '(prefers-reduced-motion: reduce)';

/** Whether the reader asked for less motion. Asked again for every movement: the setting can change. */
export function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia(REDUCED).matches;
}

export interface PlayOptions {
  duration: number;
  curve?: string;
  /** `add` puts the movement on top of one that is still running, so neither jumps. */
  composite?: CompositeOperation;
}

/** Runs one movement, or none (see above). */
export function play(element: Element, keyframes: Keyframe[], { duration, curve = CURVE.standard, composite }: PlayOptions): Animation | null {
  if (document.hidden || typeof element.animate !== 'function' || prefersReducedMotion()) return null;
  return element.animate(keyframes, { duration, easing: curve, composite });
}

/**
 * Calls `done` once what runs on the element itself has ended, and at once when nothing runs (less
 * motion, a hidden tab). Returns a function that takes the call back.
 */
export function whenStill(element: Element | null, done: () => void): () => void {
  const running = element && !document.hidden && typeof element.getAnimations === 'function' ? element.getAnimations() : [];
  let wanted = true;
  if (running.length === 0) {
    done();
  } else {
    void Promise.allSettled(running.map((animation) => animation.finished)).then(() => {
      if (wanted) done();
    });
  }
  return () => {
    wanted = false;
  };
}

/** A value that changed: the new one is on the screen at once, and a tint behind it fades. */
export function tint(element: Element): void {
  // What the reader points at, or has focus in, stays as it is.
  if (element.matches(':hover, :focus-within')) return;
  // `offset: 0`: a single keyframe counts as the last one, and the tint would grow instead of fade.
  play(element, [{ backgroundColor: 'var(--kp-accent-subtle)', offset: 0 }], { duration: DURATION.tint, curve: CURVE.exit });
}
