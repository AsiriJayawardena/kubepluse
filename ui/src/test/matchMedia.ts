/**
 * jsdom has no matchMedia. This stub answers:
 *
 * - prefers-color-scheme from a controllable system preference (dark by default);
 * - prefers-reduced-motion from setReducedMotion() (off by default);
 * - min-width and max-width queries (px or rem, 16 px per rem) against a controllable viewport
 *   width, 1280 px by default (Carbon lg: the layout the app is designed for), so tests can switch
 *   to md or sm with setViewportWidth();
 * - false for everything else (hover).
 */
type Listener = (event: MediaQueryListEvent) => void;

const DEFAULT_WIDTH = 1280;
let systemDark = true;
let reducedMotion = false;
let viewportWidth = DEFAULT_WIDTH;
const listeners = new Map<string, Set<Listener>>();

function px(value: string, unit: string): number {
  const n = Number(value);
  return unit === 'rem' || unit === 'em' ? n * 16 : n;
}

function evaluate(query: string): boolean {
  if (query.includes('prefers-color-scheme: dark')) return systemDark;
  if (query.includes('prefers-color-scheme: light')) return !systemDark;
  if (query.includes('prefers-reduced-motion: reduce')) return reducedMotion;
  const min = /min-width:\s*([\d.]+)(px|rem|em)/.exec(query);
  const max = /max-width:\s*([\d.]+)(px|rem|em)/.exec(query);
  if (min || max) {
    const okMin = !min || viewportWidth >= px(min[1] ?? '0', min[2] ?? 'px');
    const okMax = !max || viewportWidth <= px(max[1] ?? '0', max[2] ?? 'px');
    return okMin && okMax;
  }
  return false;
}

function listenersFor(query: string): Set<Listener> {
  let set = listeners.get(query);
  if (!set) {
    set = new Set();
    listeners.set(query, set);
  }
  return set;
}

export function installMatchMedia(): void {
  window.matchMedia = (query: string): MediaQueryList => {
    const set = listenersFor(query);
    const list = {
      media: query,
      get matches() {
        return evaluate(query);
      },
      onchange: null,
      addEventListener: (_type: string, listener: Listener) => set.add(listener),
      removeEventListener: (_type: string, listener: Listener) => set.delete(listener),
      addListener: (listener: Listener) => set.add(listener),
      removeListener: (listener: Listener) => set.delete(listener),
      dispatchEvent: () => false,
    };
    return list as unknown as MediaQueryList;
  };
}

function notify(filter: (query: string) => boolean): void {
  for (const [query, set] of listeners) {
    if (!filter(query)) continue;
    for (const listener of [...set]) listener({ matches: evaluate(query), media: query } as MediaQueryListEvent);
  }
}

/** Changes the system colour scheme and notifies prefers-color-scheme listeners. Wrap in act(). */
export function setSystemPrefersDark(dark: boolean): void {
  systemDark = dark;
  notify((query) => query.includes('prefers-color-scheme'));
}

/** Answers "reduce" to prefers-reduced-motion queries and notifies their listeners. */
export function setReducedMotion(reduce: boolean): void {
  reducedMotion = reduce;
  notify((query) => query.includes('prefers-reduced-motion'));
}

/**
 * Sets the viewport width for min-width/max-width queries and notifies their listeners. Call it
 * before rendering, or wrap it in act() to resize a rendered app. 360 is Carbon sm, 800 md, 1280 lg.
 */
export function setViewportWidth(width: number): void {
  viewportWidth = width;
  notify((query) => /(min|max)-width/.test(query));
}

export function resetMatchMedia(): void {
  systemDark = true;
  reducedMotion = false;
  viewportWidth = DEFAULT_WIDTH;
  listeners.clear();
}
