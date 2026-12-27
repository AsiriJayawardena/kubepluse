import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';

import { DURATION, play } from './play';

interface Place {
  x: number;
  y: number;
}

/** Where layout puts the element, whatever it is gliding through at the moment. */
function placeOf(element: HTMLElement): Place {
  return { x: element.offsetLeft, y: element.offsetTop };
}

export interface GlideOptions {
  /** Which descendants glide (default: the children). */
  parts?: string;
  duration?: number;
}

/**
 * When `change` changes, parts that layout moved glide from their old place to the new one. Layout
 * itself changes at once and only `transform` moves; a second change adds to a glide that is still
 * running, so nothing jumps. A part that holds focus or is under the pointer does not glide.
 */
export function useGlide(container: RefObject<HTMLElement | null>, change: unknown, { parts = ':scope > *', duration = DURATION.panel }: GlideOptions = {}): void {
  const places = useRef(new Map<HTMLElement, Place>());

  useLayoutEffect(() => {
    const now = new Map<HTMLElement, Place>();
    for (const element of container.current?.querySelectorAll<HTMLElement>(parts) ?? []) {
      const place = placeOf(element);
      const before = places.current.get(element);
      now.set(element, place);
      if (!before || (before.x === place.x && before.y === place.y) || element.matches(':hover, :focus-within')) continue;
      const from = `translate(${before.x - place.x}px, ${before.y - place.y}px)`;
      play(element, [{ transform: from }, { transform: 'translate(0, 0)' }], { duration, composite: 'add' });
    }
    places.current = now;
  }, [container, change, parts, duration]);

  // A place that moved for another reason (the window changed its size) is not a change to show.
  useEffect(() => {
    const root = container.current;
    if (!root) return undefined;
    const observer = new ResizeObserver(() => {
      for (const element of places.current.keys()) places.current.set(element, placeOf(element));
    });
    observer.observe(root);
    return () => observer.disconnect();
  }, [container]);
}
