import {
  CheckmarkFilled,
  CircleOutline,
  InProgress,
  MisuseOutline,
  PauseFilled,
  Pending,
  SubtractAlt,
  Undo,
  WarningAltFilled,
  type CarbonIconType,
} from '@carbon/icons-react';

import { LiveValue } from '../../motion/LiveValue';

/**
 * States (docs/specs/ui-design.md, "Status and severity"):
 *
 * - `ok`: continue, healthy, passed, ready, reporting (--kp-accent, checkmark). A checkmark is a
 *   claim: a set of checks gets one only when every check ran and passed, and a finished job only
 *   when its result is usable. Otherwise use `partial`, `failed` or `unknown`.
 * - `investigate`: needs a look, such as a silent agent (caution minor, triangle)
 * - `pause`: pause rollout ($support-error, pause)
 * - `failed`: unsafe, failed, not ready ($support-error, circle with ×)
 * - `progress`: pending or running ($icon-secondary, in-progress circle)
 * - `unknown`: skipped, unknown, not reported ($icon-secondary, outline circle)
 * - `partial`: some of it, "2 passed, 5 not run" ($icon-secondary, circle with −)
 * - `waiting`: waiting for a person (--kp-accent, circle with dots)
 * - `undone`: a change was taken back (caution minor, return arrow)
 */
export type StateKind =
  | 'ok'
  | 'investigate'
  | 'pause'
  | 'failed'
  | 'progress'
  | 'unknown'
  | 'partial'
  | 'waiting'
  | 'undone';

const ICONS: Readonly<Record<StateKind, CarbonIconType>> = {
  ok: CheckmarkFilled,
  investigate: WarningAltFilled,
  pause: PauseFilled,
  failed: MisuseOutline,
  progress: InProgress,
  unknown: CircleOutline,
  partial: SubtractAlt,
  waiting: Pending,
  undone: Undo,
};

export interface StateLabelProps {
  state: StateKind;
  /** The text, always shown: "Healthy", "Silent", "Not ready", "Running", ... */
  label: string;
  /** What counts as a change, for a label that follows the clock (default: the label). */
  value?: string;
  className?: string;
}

/** Icon shape plus text plus colour. A state that changes while it is on the screen gets a tint. */
export function StateLabel({ state, label, value = label, className }: StateLabelProps) {
  const Icon = ICONS[state];
  return (
    <LiveValue value={`${state} ${value}`} className={['kp-status', `kp-status--${state}`, className].filter(Boolean).join(' ')}>
      <Icon size={16} className="kp-status__icon" aria-hidden="true" />
      <span className="kp-status__text">{label}</span>
    </LiveValue>
  );
}
