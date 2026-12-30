import { Button } from '@carbon/react';
import { useState } from 'react';

import { describeError } from '../../api/client';
import { useUpdateSettings } from '../../api/hooks/settings';
import { useFixPolicy } from '../../api/hooks/fixes';
import { Notice } from '../feedback';
import { Dialog } from './Dialog';

export const PAUSE_KEY = 'remediation.fix.paused';

/** Says what resuming allows, with the focus on Cancel. */
export function ResumeDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const update = useUpdateSettings();
  const { data: policy } = useFixPolicy();
  const places = [
    ...(policy?.namespaces ?? []).map((ns) => `namespace ${ns}`),
    ...(policy?.objects ?? []).map((o) => `${o.kind} ${o.namespace ? `${o.namespace}/` : ''}${o.name}`),
  ];
  return (
    <Dialog
      open={open}
      size="sm"
      modalHeading="Resume fixing?"
      primaryButtonText="Resume fixing"
      secondaryButtonText="Cancel"
      primaryButtonDisabled={update.isPending}
      selectorPrimaryFocus=".cds--modal-footer .cds--btn--secondary"
      onRequestClose={onClose}
      onRequestSubmit={() => update.mutate({ set: { [PAUSE_KEY]: false }, reset: [] }, { onSuccess: onClose })}
    >
      <p className="kp-prose">
        KubePulse can then plan fixes again, and a person can approve them. Nothing is changed without an approval. It may
        change {places.length > 0 ? places.join(', ') : 'what the chart lists'}.
      </p>
      {update.error ? <Notice kind="error" title="Could not resume" body={describeError(update.error)} /> : null}
    </Dialog>
  );
}

export function ResumeFixing() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button kind="tertiary" size="sm" onClick={() => setOpen(true)}>
        Resume fixing
      </Button>
      <ResumeDialog open={open} onClose={() => setOpen(false)} />
    </>
  );
}
