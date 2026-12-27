import { useLayoutEffect, useRef } from 'react';

import type { Breakpoint } from '../../lib/breakpoints';
import { DURATION, play, whenStill } from '../../motion/play';
import type { NavMode } from './nav';
import { MAIN_CONTENT_ID } from './pageArrival';

/**
 * The content's edge moves with the nav's when the reader opens or closes it: layout gives the
 * content its new place and width at once, and it glides there in the nav's time and curve
 * (`unrolls` in motion/_motion.scss). A window that changed its size is no such change.
 */
export function useContentGlide(mode: NavMode, breakpoint: Breakpoint): void {
  const before = useRef<{ left: number; breakpoint: Breakpoint } | null>(null);
  const forget = useRef<() => void>(() => {});

  useLayoutEffect(() => {
    const content = document.getElementById(MAIN_CONTENT_ID);
    const shell = content?.closest('.kp-shell');
    if (!content || !shell) return;
    const last = before.current;
    const left = content.offsetLeft;
    before.current = { left, breakpoint };
    if (last === null || last.breakpoint !== breakpoint || last.left === left) return;

    const from = `translateX(${last.left - left}px)`;
    const glide = play(content, [{ transform: from }, { transform: 'translateX(0)' }], { duration: DURATION.panel, composite: 'add' });
    if (!glide) return;
    forget.current();
    shell.setAttribute('data-kp-gliding', '');
    forget.current = whenStill(content, () => shell.removeAttribute('data-kp-gliding'));
  }, [mode, breakpoint]);
}
