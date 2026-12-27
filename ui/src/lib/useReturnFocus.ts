import { useEffect, useState } from 'react';

/**
 * Gives the focus back to where it was when a dialog opened, once the dialog is gone. Called in the
 * dialog's own component. When that place is gone too (a "Sign in" button that became "Sign out"), or
 * the reader has moved on, it does nothing.
 */
export function useReturnFocus(): void {
  const [before] = useState(() => document.activeElement);
  useEffect(
    () => () => {
      const active = document.activeElement;
      if ((active === null || active === document.body) && before instanceof HTMLElement && before.isConnected) before.focus();
    },
    [before],
  );
}
