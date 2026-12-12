/**
 * KubePulse tokens (docs/specs/ui-design.md, "KubePulse tokens").
 *
 * Built from named @carbon/colors values. Together with palette.ts this is the only place where
 * colours are chosen; everything else uses Carbon tokens or these custom properties.
 * ThemeProvider writes them onto <html> (and /__design onto theme zones) as CSS custom properties.
 */
import { blue10, blue40, blue50, blue60, blue70, blue90, gray50, gray60, rgba } from '@carbon/colors';

/** The theme actually applied: Dark is Carbon g100, Light is Carbon g10. */
export type ResolvedTheme = 'dark' | 'light';

/** Carbon theme names, for Carbon Charts' `theme` option. */
export type CarbonThemeName = 'g100' | 'g10';

export const carbonThemeFor: Readonly<Record<ResolvedTheme, CarbonThemeName>> = {
  dark: 'g100',
  light: 'g10',
};

export const kpTokenNames = [
  '--kp-accent',
  '--kp-accent-strong',
  '--kp-accent-subtle',
  '--kp-context',
  '--kp-band',
] as const;

export type KpTokenName = (typeof kpTokenNames)[number];

export const kpTokens: Readonly<Record<ResolvedTheme, Readonly<Record<KpTokenName, string>>>> = {
  dark: {
    // Primary series, active step, healthy, passed and continue states.
    '--kp-accent': blue40,
    // Hover and selected emphasis in charts.
    '--kp-accent-strong': blue50,
    // Background of info notices, selected-row tint, added diff lines.
    '--kp-accent-subtle': blue90,
    // Baselines, pending cohort, step markers, thresholds.
    '--kp-context': gray50,
    // Forecast and prediction intervals: Blue 40 at 24% opacity.
    '--kp-band': rgba(blue40, 0.24),
  },
  light: {
    '--kp-accent': blue60,
    '--kp-accent-strong': blue70,
    '--kp-accent-subtle': blue10,
    '--kp-context': gray60,
    // Blue 60 at 16% opacity.
    '--kp-band': rgba(blue60, 0.16),
  },
};

/** Writes the --kp-* custom properties for `theme` onto `element` (default: <html>). */
export function applyKpTokens(theme: ResolvedTheme, element: HTMLElement = document.documentElement): void {
  for (const name of kpTokenNames) {
    element.style.setProperty(name, kpTokens[theme][name]);
  }
}

/** The --kp-* custom properties as a React style object, for theme zones such as /__design. */
export function kpTokenStyle(theme: ResolvedTheme): Record<KpTokenName, string> {
  return { ...kpTokens[theme] };
}
