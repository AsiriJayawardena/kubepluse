/**
 * jsdom has no matchMedia. This stub answers prefers-color-scheme from a controllable system
 * preference (dark by default) and reports false for every other query (breakpoints, reduced motion).
 */
type Listener = (event: MediaQueryListEvent) => void;

let systemDark = true;
const listeners = new Map<string, Set<Listener>>();

function evaluate(query: string): boolean {
  if (query.includes('prefers-color-scheme: dark')) return systemDark;
  if (query.includes('prefers-color-scheme: light')) return !systemDark;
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

/** Changes the system colour scheme and notifies prefers-color-scheme listeners. Wrap in act(). */
export function setSystemPrefersDark(dark: boolean): void {
  systemDark = dark;
  for (const [query, set] of listeners) {
    if (!query.includes('prefers-color-scheme')) continue;
    for (const listener of set) listener({ matches: evaluate(query), media: query } as MediaQueryListEvent);
  }
}

export function resetMatchMedia(): void {
  systemDark = true;
  listeners.clear();
}
