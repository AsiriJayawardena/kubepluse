import { useLayoutEffect, useState, type RefObject } from 'react';

import { whenStill } from './play';

/**
 * Keeps a part on the screen until its way out has ended: render it while `present`, and set
 * `data-kp-leaving` on it while `leaving` (the `presence` mixin in _motion.scss moves it). Where
 * nothing moves it is gone at once.
 */
export function usePresence(open: boolean, ref: RefObject<Element | null>): { present: boolean; leaving: boolean } {
  const [phase, setPhase] = useState<'here' | 'leaving' | 'gone'>(open ? 'here' : 'gone');
  if (open && phase !== 'here') setPhase('here');
  if (!open && phase === 'here') setPhase('leaving');

  useLayoutEffect(() => {
    if (phase !== 'leaving') return undefined;
    return whenStill(ref.current, () => setPhase('gone'));
  }, [phase, ref]);

  return { present: phase !== 'gone', leaving: phase === 'leaving' };
}
