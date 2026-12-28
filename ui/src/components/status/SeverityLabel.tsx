import {
  Information,
  InformationSquareFilled,
  Misuse,
  WarningAltFilled,
  WarningDiamondFill,
  type CarbonIconType,
} from '@carbon/icons-react';

import type { Severity } from '../../api/types';
import { LiveValue } from '../../motion/LiveValue';
import { SEVERITY_LABEL } from './severity';

/**
 * Severity shapes (docs/specs/ui-design.md, "Status and severity"): each level has its own icon
 * shape as well as its colour, and always a text label.
 */
const ICONS: Readonly<Record<Severity, CarbonIconType>> = {
  critical: Misuse, // filled circle with ×
  high: WarningDiamondFill, // filled diamond with !
  medium: WarningAltFilled, // filled triangle with !
  low: InformationSquareFilled, // filled square with i
  info: Information, // outline circle with i
};

export interface SeverityLabelProps {
  severity: Severity;
  /** Replaces the default text ("Critical", "High", ...), e.g. "3 critical". */
  children?: string;
  className?: string;
}

/** Icon shape plus text plus colour; never a coloured badge alone. One that changes gets a tint. */
export function SeverityLabel({ severity, children, className }: SeverityLabelProps) {
  const Icon = ICONS[severity];
  return (
    <LiveValue value={`${severity} ${children ?? ''}`} className={['kp-status', `kp-status--${severity}`, className].filter(Boolean).join(' ')}>
      <Icon size={16} className="kp-status__icon" aria-hidden="true" />
      <span className="kp-status__text">{children ?? SEVERITY_LABEL[severity]}</span>
    </LiveValue>
  );
}
