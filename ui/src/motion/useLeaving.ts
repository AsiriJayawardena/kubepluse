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

/** Keeps items that left a list on the screen until their way out has ended (`gone`). */
export function useLeaving<T>(items: readonly T[], idOf: (item: T) => string): { shown: readonly Shown<T>[]; gone: (id: string) => void } {
  const [shown, setShown] = useState<readonly Shown<T>[]>(() => items.map((item) => ({ item, leaving: false })));
  const next = withLeaving(shown, items, idOf);
  if (next !== shown) setShown(next);
  const gone = useCallback((id: string) => setShown((now) => now.filter((entry) => !entry.leaving || idOf(entry.item) !== id)), [idOf]);
  return { shown: next, gone };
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
