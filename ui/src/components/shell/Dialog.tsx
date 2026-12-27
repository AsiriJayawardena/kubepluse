import { FeatureFlags, Modal } from '@carbon/react';
import type { ComponentProps } from 'react';

import { useReturnFocus } from '../../lib/useReturnFocus';

function FocusReturn() {
  useReturnFocus();
  return null;
}

/**
 * Carbon's Modal with a way in and a way out (docs/specs/ui-design.md, "Motion"): with its presence
 * flag it is mounted while it shows, slides and fades, and is gone at once under "reduce motion".
 * When it is gone the focus returns to where it was.
 */
export function Dialog({ children, ...modal }: ComponentProps<typeof Modal>) {
  return (
    <FeatureFlags enablePresence>
      <Modal {...modal}>
        <FocusReturn />
        {children}
      </Modal>
    </FeatureFlags>
  );
}
