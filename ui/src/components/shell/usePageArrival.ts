import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { useLocation, useNavigationType, type Location } from 'react-router';

import { CURVE, DURATION, play } from '../../motion/play';
import { MAIN_CONTENT_ID } from './pageArrival';

/** What a reader does to move by himself; from then on the page is his. */
const READER_MOVES = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
const GIVE_UP_MS = 10_000;

/** Tries now, and again whenever the page gets more content, until it works or the reader moves. */
function untilItWorks(page: HTMLElement, attempt: () => boolean): () => void {
  if (attempt()) return () => {};
  const observer = new MutationObserver(() => {
    if (attempt()) stop();
  });
  const timer = window.setTimeout(() => stop(), GIVE_UP_MS);
  function stop() {
    observer.disconnect();
    window.clearTimeout(timer);
    for (const type of READER_MOVES) window.removeEventListener(type, stop, true);
  }
  observer.observe(page, { childList: true, subtree: true });
  for (const type of READER_MOVES) window.addEventListener(type, stop, { capture: true, passive: true });
  return stop;
}

function sectionId(hash: string): string {
  try {
    return decodeURIComponent(hash.slice(1));
  } catch {
    return '';
  }
}

function showSection(id: string): boolean {
  const section = document.getElementById(id);
  // A section below one that still loads is on the page, but out of sight (data.scss, "kp-section").
  if (!section || section.checkVisibility?.() === false) return false;
  section.scrollIntoView?.({ block: 'start' });
  const heading = section.querySelector<HTMLElement>('h1, h2, h3') ?? section;
  if (!heading.hasAttribute('tabindex')) heading.setAttribute('tabindex', '-1');
  heading.focus({ preventScroll: true });
  return true;
}

function scrollBackTo(y: number): boolean {
  window.scrollTo(0, y);
  return window.scrollY >= y - 1;
}

const STORAGE_KEY = 'kubepulse.scroll';
const placeKey = (location: Location) => `${location.key} ${location.pathname}`;

/** Where the reader was on the pages of this tab, kept over a reload and a visit to another site. */
function storedPositions(): Map<string, number> {
  const [visit] = window.performance.getEntriesByType?.('navigation') ?? [];
  // An address that was typed or opened anew starts at the top.
  if (!visit || (visit as PerformanceNavigationTiming).type === 'navigate') return new Map();
  try {
    return new Map(JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? '[]') as [string, number][]);
  } catch {
    return new Map();
  }
}

function storePositions(positions: ReadonlyMap<string, number>): void {
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify([...positions]));
  } catch {
    // Storage unavailable: a reload starts at the top.
  }
}

/**
 * Scroll, focus and the fade when the page changes (docs/specs/ui-design.md, "Moving between pages"):
 *
 * - a followed link opens at the top, fades in, and its title takes the focus;
 * - back and forward return to the old position at once, without a fade;
 * - a link to a section scrolls to it and focuses its heading, also when it appears later;
 * - a change in the address of the same page (a filter) moves nothing.
 *
 * Returns the flag for TitleFocusContext.
 */
export function usePageArrival(): RefObject<boolean> {
  const location = useLocation();
  const how = useNavigationType();
  const titleWaits = useRef(false);
  const arrival = useRef<{ location: Location; before: Location | null } | null>(null);
  const [positions] = useState(storedPositions);

  useEffect(() => {
    const onScroll = () => {
      if (arrival.current) positions.set(placeKey(arrival.current.location), window.scrollY);
    };
    const onLeave = () => storePositions(positions);
    // The browser would move the old page before the new one is there.
    window.history.scrollRestoration = 'manual';
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('pagehide', onLeave);
    return () => {
      window.history.scrollRestoration = 'auto';
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('pagehide', onLeave);
    };
  }, [positions]);

  useLayoutEffect(() => {
    const page = document.getElementById(MAIN_CONTENT_ID);
    if (!page) return undefined;
    if (arrival.current?.location !== location) arrival.current = { location, before: arrival.current?.location ?? null };
    const { before } = arrival.current;

    const y = positions.get(placeKey(location)) ?? 0;
    const back = before === null ? y > 0 : how === 'POP';
    const section = back ? '' : sectionId(location.hash);
    if (before?.pathname === location.pathname && section === '') return undefined;

    if (before !== null && !back) {
      window.scrollTo(0, 0);
      play(page, [{ opacity: 0 }, { opacity: 1 }], { duration: DURATION.page, curve: CURVE.entrance });
    }
    if (section !== '') {
      titleWaits.current = false;
      return untilItWorks(page, () => showSection(section));
    }
    if (before !== null) {
      titleWaits.current = true;
      (page.querySelector<HTMLElement>('h1') ?? page).focus({ preventScroll: true });
    }
    return back ? untilItWorks(page, () => scrollBackTo(y)) : undefined;
  }, [location, how, positions]);

  return titleWaits;
}
