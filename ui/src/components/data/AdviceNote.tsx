import { Information } from '@carbon/icons-react';
import type { ReactNode } from 'react';

/**
 * The line that leads a section whose contents change nothing by themselves (suggestions, Explain
 * with AI, rollback proposals; docs/specs/ui-design.md, "Navigation and views"). Quiet text on
 * purpose, not a notice: it is always there, so it must not be louder than the finding or the likely
 * cause next to it.
 */
export function AdviceNote({ lead, children }: { lead: string; children?: ReactNode }) {
  return (
    <p className="kp-advice">
      <Information size={16} aria-hidden="true" className="kp-advice__icon" />
      <span>
        <strong className="kp-advice__lead">{lead}</strong>
        {children ? <> {children}</> : null}
      </span>
    </p>
  );
}
