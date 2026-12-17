/**
 * Chart palette (docs/specs/ui-design.md, "Data palette"). Built from named @carbon/colors values.
 * Charts take `options.color.scale` from colorScale() and `options.theme` from ThemeProvider.
 */
import {
  blue10,
  blue20,
  blue30,
  blue40,
  blue50,
  blue60,
  blue70,
  blue80,
  blue90,
  cyan40,
  cyan60,
  gray50,
  gray60,
  purple40,
  orange40,
  orange60,
  purple60,
  red40,
  red60,
  teal40,
  teal60,
  yellow30,
  yellow50,
} from '@carbon/colors';

import type { ResolvedTheme } from './tokens';

/** At most four series per chart; split larger sets into small multiples. */
export const MAX_SERIES = 4;

type Slots = readonly [string, string, string, string];

/** Categorical slots 1–4: Blue, Cyan, Teal, Purple. */
export const paletteSlots: Readonly<Record<ResolvedTheme, Slots>> = {
  dark: [blue40, cyan40, teal40, purple40],
  light: [blue60, cyan60, teal60, purple60],
};

/** Context colour: baselines, the pending cohort, step markers and thresholds. */
export const contextColor: Readonly<Record<ResolvedTheme, string>> = {
  dark: gray50,
  light: gray60,
};

/**
 * Sequential scale for heatmaps and risk, low to high, seven steps.
 * Dark runs Blue 90 to Blue 30 (low values sit close to the background); light runs Blue 10 to Blue 70.
 */
export const sequentialScale: Readonly<Record<ResolvedTheme, readonly string[]>> = {
  dark: [blue90, blue80, blue70, blue60, blue50, blue40, blue30],
  light: [blue10, blue20, blue30, blue40, blue50, blue60, blue70],
};

/**
 * Maps series names to palette slots in order, for Carbon Charts' `color.scale`.
 * Throws when given more than MAX_SERIES names.
 */
export function colorScale(theme: ResolvedTheme, seriesNames: readonly string[]): Record<string, string> {
  if (seriesNames.length > MAX_SERIES) {
    throw new Error(
      `A chart shows at most ${MAX_SERIES} series (got ${seriesNames.length}); split it into small multiples.`,
    );
  }
  const slots = paletteSlots[theme];
  return Object.fromEntries(seriesNames.map((name, i) => [name, slots[i] as string]));
}

/** Series names on the cohort chart. */
export const COHORT_LABEL = { upgraded: 'Upgraded', pending: 'Pending' } as const;

/**
 * Cohort chart colours (docs/specs/ui-design.md, "Charts"): the upgraded cohort in slot 1, the
 * pending cohort (the control group) in the context colour.
 */
export function cohortColorScale(theme: ResolvedTheme, seriesNames: readonly string[]): Record<string, string> {
  return Object.fromEntries(
    seriesNames.map((name) => [name, name === COHORT_LABEL.pending ? contextColor[theme] : paletteSlots[theme][0]]),
  );
}

/**
 * Detection markers on charts, by risk band (lib/risk.ts). Warm hues are for attention states only:
 * yellow for low, orange for investigate, red for high. The band's name is always in the marker's
 * label and in the page's detections list, so colour is never the only signal.
 */
export const riskColors: Readonly<Record<ResolvedTheme, Readonly<Record<'low' | 'investigate' | 'high', string>>>> = {
  dark: { low: yellow30, investigate: orange40, high: red40 },
  light: { low: yellow50, investigate: orange60, high: red60 },
};
