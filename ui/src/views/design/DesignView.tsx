import { Column, Grid } from '@carbon/react';
import type { CSSProperties } from 'react';

import { Banner, FEEDBACK_KINDS, Notice, Toast, type FeedbackKind } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { SEVERITIES } from '../../components/status/severity';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';
import { contextColor, paletteSlots, sequentialScale } from '../../theme/palette';
import { kpTokenNames, kpTokenStyle, type ResolvedTheme } from '../../theme/tokens';
import './design.scss';
import { MotionSamples } from './MotionSamples';

const THEMES: readonly { theme: ResolvedTheme; label: string }[] = [
  { theme: 'dark', label: 'Dark (g100)' },
  { theme: 'light', label: 'Light (g10)' },
];

const SAMPLE: Readonly<Record<FeedbackKind, { title: string; body: string }>> = {
  info: { title: 'Assessment completed', body: '12 findings for target 1.24.' },
  success: { title: 'Validation passed', body: 'The suggestion passed every validation step.' },
  warning: { title: 'Showing stale data', body: 'Last updated 3 minutes ago.' },
  error: { title: 'Rollout paused', body: 'Pod-to-pod probes fail on upgraded nodes.' },
};

const STATES: readonly { state: StateKind; label: string }[] = [
  { state: 'ok', label: 'Healthy' },
  { state: 'investigate', label: 'Investigate' },
  { state: 'pause', label: 'Pause rollout' },
  { state: 'failed', label: 'Unsafe: example reason' },
  { state: 'progress', label: 'Running' },
  { state: 'unknown', label: 'Unknown' },
  { state: 'partial', label: '2 passed, 5 not run' },
  { state: 'waiting', label: 'Waiting for your approval' },
  { state: 'undone', label: 'Undone' },
];

function Swatch({ color, label }: { color: string; label: string }) {
  return (
    <li className="kp-design__swatch-item">
      <span className="kp-design__swatch" style={{ background: color }} aria-hidden="true" />
      <code className="kp-code">{label}</code>
    </li>
  );
}

/**
 * Route `/__design`, dev builds only (routes.ts drops it from production bundles).
 * Tokens, palette, status labels and notification surfaces in both themes, side by side in theme
 * zones. NotificationPanel joins when it is built.
 */
export function DesignView() {
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Design reference"
          description="Dev builds only. KubePulse tokens, the chart palette and notification surfaces in both themes (docs/specs/ui-design.md)."
        />
      </Column>
      <Column sm={4} md={8} lg={16} className="kp-design__motion">
        <MotionSamples />
      </Column>
      {THEMES.map(({ theme, label }) => (
        <Column key={theme} sm={4} md={8} lg={8}>
          <section
            data-kp-theme={theme}
            className="kp-theme-zone kp-design__zone"
            style={kpTokenStyle(theme) as CSSProperties}
            aria-labelledby={`kp-design-${theme}`}
          >
            <h2 id={`kp-design-${theme}`} className="kp-page__section-title">
              {label}
            </h2>

            <h3 className="kp-design__heading">KubePulse tokens</h3>
            <ul className="kp-design__swatches">
              {kpTokenNames.map((name) => (
                <Swatch key={name} color={`var(${name})`} label={name} />
              ))}
            </ul>

            <h3 className="kp-design__heading">Data palette</h3>
            <ul className="kp-design__swatches">
              {paletteSlots[theme].map((color, i) => (
                <Swatch key={color} color={color} label={`slot ${i + 1}`} />
              ))}
              <Swatch color={contextColor[theme]} label="context" />
            </ul>

            <h3 className="kp-design__heading">Sequential scale</h3>
            <ul className="kp-design__swatches">
              {sequentialScale[theme].map((color, i) => (
                <Swatch key={color} color={color} label={`${i + 1}`} />
              ))}
            </ul>

            <h3 className="kp-design__heading">Severity labels</h3>
            <ul className="kp-design__labels">
              {SEVERITIES.map((severity) => (
                <li key={severity}>
                  <SeverityLabel severity={severity} />
                </li>
              ))}
            </ul>

            <h3 className="kp-design__heading">State labels</h3>
            <ul className="kp-design__labels">
              {STATES.map(({ state, label }) => (
                <li key={state}>
                  <StateLabel state={state} label={label} />
                </li>
              ))}
            </ul>

            <h3 className="kp-design__heading">Notices</h3>
            <div className="kp-design__stack">
              {FEEDBACK_KINDS.map((kind) => (
                <Notice key={kind} kind={kind} title={SAMPLE[kind].title} body={SAMPLE[kind].body} />
              ))}
            </div>

            <h3 className="kp-design__heading">Banners</h3>
            <div className="kp-design__stack">
              {FEEDBACK_KINDS.map((kind) => (
                <Banner key={kind} kind={kind} title={SAMPLE[kind].title} body={SAMPLE[kind].body} />
              ))}
            </div>

            <h3 className="kp-design__heading">Toasts</h3>
            <div className="kp-design__stack">
              {FEEDBACK_KINDS.map((kind) => (
                <Toast key={kind} kind={kind} title={SAMPLE[kind].title} body={SAMPLE[kind].body} />
              ))}
            </div>
          </section>
        </Column>
      ))}
    </Grid>
  );
}
