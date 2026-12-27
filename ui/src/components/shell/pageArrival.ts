import { createContext, type RefObject } from 'react';

/** Carbon's `Content`, the page region: the target of "Skip to main content". */
export const MAIN_CONTENT_ID = 'main-content';

/**
 * True while the title of the page still wants the focus: a link was followed, and the title may
 * show only after the page has its data. PageHeader reads it when it mounts.
 */
export const TitleFocusContext = createContext<RefObject<boolean> | null>(null);

/** Nothing on the page holds the focus, so moving it takes nothing away from the reader. */
export function focusIsFree(): boolean {
  const active = document.activeElement;
  return active === null || active === document.body || active.id === MAIN_CONTENT_ID;
}
