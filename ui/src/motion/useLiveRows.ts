import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';

import { CURVE, DURATION, play, tint, whenStill } from './play';
import { useGlide } from './useGlide';
import { useLeaving, type Shown } from './useLeaving';

/** More new rows than this at once just stand there: nobody can follow them all. */
const MOVES_AT_MOST = 5;
/** The header that stays above the page: a row under it is out of sight. */
const HEADER_PX = 48;
const ROW = '[data-kp-row]';
/** After any of these the reader may have turned away from the list. */
const READER_MOVES = ['pointerover', 'pointerout', 'focusin', 'focusout', 'scroll'] as const;
const NONE: ReadonlySet<string> = new Set();

/** Goes on the element of a row, and tells the list which row it is. */
export function rowMark(id: string, leaving: boolean) {
  return { 'data-kp-row': id, 'data-kp-leaving': leaving ? '' : undefined };
}

/** The top of the element has gone under the header. */
export function isScrolledInto(element: Element | null | undefined): boolean {
  const box = element?.getClientRects()[0];
  return box !== undefined && box.top < HEADER_PX;
}

/** The reader has scrolled into the list, points at one of its rows, or has focus in one. */
function isBusy(list: HTMLElement | null): boolean {
  if (!list) return false;
  return list.querySelector(`${ROW}:hover, ${ROW}:focus-within`) !== null || isScrolledInto(list.querySelector(ROW));
}

interface Seen {
  view: string | null;
  ids: ReadonlySet<string>;
  /** Those that came last, when there were few enough to show their coming. */
  fresh: ReadonlySet<string>;
}

export interface LiveRows<T> {
  /** The rows to draw, each with `rowMark` on its element. */
  shown: readonly Shown<T>[];
  /** How many new rows wait because the reader is busy with the list. */
  waiting: number;
  letIn: () => void;
}

/**
 * A list that changes while it is read (docs/specs/ui-design.md, "Motion", Live rows): a few new rows
 * fade in with a tint, one that left fades out, and the others glide to their new place. New rows wait
 * while the reader is busy with the list, and come in when the reader turns away or asks for them.
 *
 * `view` says which rows the list shows: its filters, order and number of loaded pages. Rows that come
 * with another view are what the reader asked for, not news. Null: a list that shows no changes.
 */
export function useLiveRows<T>(list: RefObject<HTMLElement | null>, rows: readonly T[], idOf: (row: T) => string, view: string | null): LiveRows<T> {
  const ids = rows.map(idOf);
  const [seen, setSeen] = useState<Seen>(() => ({ view, ids: new Set(ids), fresh: NONE }));
  const [held, setHeld] = useState(false);
  let now = seen;
  if (seen.view !== view) {
    now = { view, ids: new Set(ids), fresh: NONE };
    setSeen(now);
  }
  const fresh = view === null ? 0 : ids.filter((id) => !now.ids.has(id)).length;
  const { shown, gone } = useLeaving(fresh > 0 ? rows.filter((row) => now.ids.has(idOf(row))) : rows, idOf, view);

  const latest = useRef<readonly string[]>(ids);
  const letIn = useCallback(() => {
    setSeen((before) => {
      const came = latest.current.filter((id) => !before.ids.has(id));
      return { view: before.view, ids: new Set(latest.current), fresh: came.length > 0 && came.length <= MOVES_AT_MOST ? new Set(came) : NONE };
    });
  }, []);

  // Before the browser paints: new rows come in at once, or wait. One that left is forgotten, so that it is news when it returns.
  const known = now.ids.size;
  useLayoutEffect(() => {
    latest.current = ids;
    if (view === null || (fresh === 0 && known <= ids.length)) return;
    const busy = fresh > 0 && isBusy(list.current);
    setHeld(busy);
    if (!busy) letIn();
  }, [ids, view, fresh, known, list, letIn]);

  const waiting = held ? fresh : 0;
  const waits = waiting > 0;
  useEffect(() => {
    if (!waits) return undefined;
    let frame = 0;
    const look = () => {
      frame = 0;
      if (!isBusy(list.current)) letIn();
    };
    const soon = () => {
      if (frame === 0) frame = window.requestAnimationFrame(look);
    };
    for (const type of READER_MOVES) window.addEventListener(type, soon, { capture: true, passive: true });
    return () => {
      window.cancelAnimationFrame(frame);
      for (const type of READER_MOVES) window.removeEventListener(type, soon, true);
    };
  }, [waits, list, letIn]);

  useGlide(list, view === null ? null : shown, { parts: ROW, duration: DURATION.row, view });

  useLayoutEffect(() => {
    if (seen.fresh.size === 0) return;
    for (const row of list.current?.querySelectorAll<HTMLElement>(ROW) ?? []) {
      if (!seen.fresh.has(row.dataset.kpRow ?? '') || row.matches(':hover, :focus-within')) continue;
      play(row, [{ opacity: 0, offset: 0 }], { duration: DURATION.row, curve: CURVE.entrance });
      // Carbon paints the cells of a table, not its rows.
      for (const part of row instanceof HTMLTableRowElement ? row.cells : [row]) tint(part);
    }
  }, [seen.fresh, list]);

  useLayoutEffect(() => {
    if (view === null) return undefined;
    const leaving = list.current?.querySelectorAll<HTMLElement>(`${ROW}[data-kp-leaving]`) ?? [];
    const waits = [...leaving].map((row) => whenStill(row, () => gone(row.dataset.kpRow ?? '')));
    return () => waits.forEach((takeBack) => takeBack());
  }, [shown, view, list, gone]);

  return { shown, waiting, letIn };
}
