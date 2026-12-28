import { useLayoutEffect, useState, useSyncExternalStore, type RefObject } from 'react';

import { CURVE, DURATION, play, tint, whenStill } from './play';
import { useGlide } from './useGlide';
import { useLeaving, type Shown } from './useLeaving';

/** More new rows than this at once just stand there: nobody can follow them all. */
const MOVES_AT_MOST = 5;
/** The header that stays above the page: a row under it is out of sight. */
const HEADER_PX = 48;
const ROW = '[data-kp-row]';
/** With any of these the reader may turn to the list, or away from it. */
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

/**
 * The reader points at the list, has focus in a row or on the button for new rows, or has scrolled into
 * the list. Focus on a column's header is none of these: it stays there after a click that sorts.
 */
function isBusy(list: HTMLElement | null): boolean {
  if (!list) return false;
  return list.matches(':hover') || list.querySelector(`${ROW}:focus-within, [aria-live]:focus-within`) !== null || isScrolledInto(list.querySelector(ROW));
}

/** Calls `changed` with the next frame after a move of the reader: focus and pointer are in their new place by then. */
function onReaderMoves(changed: () => void): () => void {
  let frame = 0;
  const soon = () => {
    window.cancelAnimationFrame(frame);
    frame = window.requestAnimationFrame(changed);
  };
  for (const type of READER_MOVES) window.addEventListener(type, soon, { capture: true, passive: true });
  return () => {
    window.cancelAnimationFrame(frame);
    for (const type of READER_MOVES) window.removeEventListener(type, soon, true);
  };
}

const nothingToWatch = () => () => {};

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
  const came = view === null || seen.view !== view ? [] : ids.filter((id) => !seen.ids.has(id));
  const news = came.length > 0;
  const busy = useSyncExternalStore(news ? onReaderMoves : nothingToWatch, () => news && isBusy(list.current));

  function letIn() {
    setSeen({ view, ids: new Set(ids), fresh: news && came.length <= MOVES_AT_MOST ? new Set(came) : NONE });
  }
  // One that left is forgotten, so that it is news when it returns.
  if (seen.view !== view || (news ? !busy : view !== null && seen.ids.size > new Set(ids).size)) letIn();

  const { shown, gone } = useLeaving(busy ? rows.filter((row) => seen.ids.has(idOf(row))) : rows, idOf, view);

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

  return { shown, waiting: busy ? came.length : 0, letIn };
}
