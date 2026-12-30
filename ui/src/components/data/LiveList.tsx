import { Button } from '@carbon/react';
import { useRef, type ReactNode } from 'react';

import { count } from '../../lib/format';
import type { Shown } from '../../motion/useLeaving';
import { isScrolledInto, useLiveRows } from '../../motion/useLiveRows';

/** Makes a list live: what changes while it is read is shown (docs/specs/ui-design.md, "Motion"). */
export interface Live {
  /** What one row is, for "3 new incidents". */
  noun: string;
  /** Which rows are asked for (viewOf.ts). Left out when that never changes. */
  view?: string;
}

export interface LiveListProps<T> {
  rows: readonly T[];
  idOf: (row: T) => string;
  live: Live | undefined;
  /** The order of the rows, when the reader can change it. */
  order?: string;
  /** Draws the list. Every row's element carries `rowMark(id, leaving)`. */
  children: (shown: readonly Shown<T>[]) => ReactNode;
}

/**
 * The rows of a list, drawn by `children`. New ones wait behind a button that floats over the list
 * while the reader has scrolled into it, points at it or has focus in it.
 */
export function LiveList<T>({ rows, idOf, live, order = '', children }: LiveListProps<T>) {
  const list = useRef<HTMLDivElement>(null);
  const { shown, waiting, letIn } = useLiveRows(list, rows, idOf, live ? `${live.view ?? ''} ${order}` : null);

  function show() {
    letIn();
    // The button is gone now: the list takes its focus.
    list.current?.focus({ preventScroll: true });
    if (isScrolledInto(list.current)) list.current?.scrollIntoView({ block: 'start' });
  }

  return (
    <div ref={list} className="kp-live-list" tabIndex={live ? -1 : undefined}>
      {live ? (
        <div aria-live="polite" aria-atomic="true" className="kp-live-list__news">
          {waiting > 0 ? (
            <Button size="sm" className="kp-appears" onClick={show}>
              {count(waiting, `new ${live.noun}`)}
            </Button>
          ) : null}
        </div>
      ) : null}
      {children(shown)}
    </div>
  );
}
