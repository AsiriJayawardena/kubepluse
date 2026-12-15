import {
  CheckmarkFilled,
  CircleOutline,
  InProgress,
  MisuseOutline,
  PauseFilled,
  WarningAltFilled,
  type CarbonIconType,
} from '@carbon/icons-react';

/**
 * States (docs/specs/ui-design.md, "Status and severity"):
 *
 * - `ok`: continue, healthy, passed, ready, reporting (--kp-accent, checkmark)
 * - `investigate`: needs a look, such as a silent agent (caution minor, triangle)
 * - `pause`: pause rollout ($support-error, pause)
 * - `failed`: unsafe, failed, not ready ($support-error, circle with ×)
 * - `progress`: pending or running ($icon-secondary, in-progress circle)
 * - `unknown`: skipped, unknown, not reported ($icon-secondary, outline circle)
 */
export type StateKind = 'ok' | 'investigate' | 'pause' | 'failed' | 'progress' | 'unknown';

const ICONS: Readonly<Record<StateKind, CarbonIconType>> = {
  ok: CheckmarkFilled,
  investigate: WarningAltFilled,
  pause: PauseFilled,
  failed: MisuseOutline,
  progress: InProgress,
  unknown: CircleOutline,
};

export interface StateLabelProps {
  state: StateKind;
  /** The text, always shown: "Healthy", "Silent", "Not ready", "Running", ... */
  label: string;
  className?: string;
}

/** Icon shape plus text plus colour. */
export function StateLabel({ state, label, className }: StateLabelProps) {
  const Icon = ICONS[state];
  return (
    <span className={['kp-status', `kp-status--${state}`, className].filter(Boolean).join(' ')}>
      <Icon size={16} className="kp-status__icon" aria-hidden="true" />
      <span className="kp-status__text">{label}</span>
    </span>
  );
}
