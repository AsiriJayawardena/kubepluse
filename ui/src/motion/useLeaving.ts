import { useCallback, useLayoutEffect, useRef, useState } from 'react';

import { whenStill } from './play';

export interface Shown<T> {
  item: T;
  /** It has left the list and is on its way out. */
  leaving: boolean;
}

/**
 * The list as it is on the screen: today's items in their order, and each one that left still behind
 * the item it stood behind. Returns `shown` itself when nothing changed.
 */
export function withLeaving<T>(shown: readonly Shown<T>[], items: readonly T[], idOf: (item: T) => string): readonly Shown<T>[] {
  const ids = new Set(items.map(idOf));
  const next: Shown<T>[] = items.map((item) => ({ item, leaving: false }));
  shown.forEach((entry, index) => {
    if (ids.has(idOf(entry.item))) return;
    let at = 0;
    for (let i = index - 1; i >= 0 && at === 0; i -= 1) {
      const neighbour = shown[i];
      if (neighbour) at = next.findIndex((other) => idOf(other.item) === idOf(neighbour.item)) + 1;
    }
    next.splice(at, 0, { item: entry.item, leaving: true });
  });
  const same = next.length === shown.length && next.every((entry, i) => entry.item === shown[i]?.item && entry.leaving === shown[i]?.leaving);
  return same ? shown : next;
}

function still<T>(items: readonly T[]): readonly Shown<T>[] {
  return items.map((item) => ({ item, leaving: false }));
}

/**
 * Keeps items that left a list on the screen until their way out has ended (`gone`). With another
 * `view` (a filter, say) the old items are gone at once, and with `view` null they always are.
 */
export function useLeaving<T>(
  items: readonly T[],
  idOf: (item: T) => string,
  view: string | null = '',
): { shown: readonly Shown<T>[]; gone: (id: string) => void } {
  const [state, setState] = useState(() => ({ view, shown: still(items) }));
  const gone = useCallback(
    (id: string) => setState((now) => ({ ...now, shown: now.shown.filter((entry) => !entry.leaving || idOf(entry.item) !== id) })),
    [idOf],
  );
  if (view === null) return { shown: still(items), gone };
  const shown = state.view === view ? withLeaving(state.shown, items, idOf) : still(items);
  if (shown !== state.shown) setState({ view, shown });
  return { shown, gone };
}

/** The ref of one such item: calls `gone(id)` when it has left the screen. */
export function useLeave<T extends Element>(id: string, leaving: boolean, gone: (id: string) => void) {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    if (!leaving) return undefined;
    return whenStill(ref.current, () => gone(id));
  }, [id, leaving, gone]);
  return ref;
}
