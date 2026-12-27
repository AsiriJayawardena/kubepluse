import { useLayoutEffect, useRef, type ReactNode } from 'react';

import { tint } from './play';

export interface LiveValueProps {
  /** What the reader sees, as something that can be compared. Null while it is not known. */
  value: string | number | null | undefined;
  children: ReactNode;
  className?: string;
  'aria-hidden'?: 'true';
}

/**
 * A value that can change while it is on the screen. The new one shows at once and its tint fades;
 * nothing counts up. The first value, and one that was not known before, is no change.
 */
export function LiveValue({ value, children, className, 'aria-hidden': ariaHidden }: LiveValueProps) {
  const ref = useRef<HTMLSpanElement>(null);
  const before = useRef(value);
  useLayoutEffect(() => {
    const changed = before.current != null && value != null && before.current !== value;
    before.current = value;
    if (changed && ref.current) tint(ref.current);
  }, [value]);
  return (
    <span ref={ref} className={className} aria-hidden={ariaHidden}>
      {children}
    </span>
  );
}
