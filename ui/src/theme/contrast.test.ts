import { g10, g100 } from '@carbon/themes';
import { describe, expect, it } from 'vitest';

import { contrastRatio, WCAG_AA_GRAPHICS, WCAG_AA_TEXT } from './contrast';
import { colorScale, contextColor, MAX_SERIES, paletteSlots, riskColors } from './palette';
import { kpTokens, type ResolvedTheme } from './tokens';

// WCAG 2.1 AA in both themes (docs/specs/ui-design.md, "Accessibility" and "Enforcement").
const carbon: Record<ResolvedTheme, { background: string; layer01: string; textPrimary: string; textSecondary: string; supportInfo: string }> = {
  dark: g100,
  light: g10,
};

const THEMES: readonly ResolvedTheme[] = ['dark', 'light'];

describe.each(THEMES)('contrast, %s theme', (theme) => {
  const t = kpTokens[theme];
  const { background, layer01 } = carbon[theme];
  const surfaces = { background, layer01 };

  it.each(['--kp-accent', '--kp-accent-strong', '--kp-context'] as const)(
    '%s reaches 3:1 against $background and $layer-01',
    (token) => {
      for (const surface of Object.values(surfaces)) {
        expect(contrastRatio(t[token], surface)).toBeGreaterThanOrEqual(WCAG_AA_GRAPHICS);
      }
    },
  );

  it('palette slots and the context colour reach 3:1 against $background and $layer-01', () => {
    for (const color of [...paletteSlots[theme], contextColor[theme]]) {
      for (const surface of Object.values(surfaces)) {
        expect(contrastRatio(color, surface)).toBeGreaterThanOrEqual(WCAG_AA_GRAPHICS);
      }
    }
  });

  it('detection risk colours reach 3:1 against $background and $layer-01', () => {
    for (const color of Object.values(riskColors[theme])) {
      for (const surface of Object.values(surfaces)) {
        expect(contrastRatio(color, surface)).toBeGreaterThanOrEqual(WCAG_AA_GRAPHICS);
      }
    }
  });

  it('notice text on --kp-accent-subtle reaches 4.5:1', () => {
    const subtle = t['--kp-accent-subtle'];
    expect(contrastRatio(carbon[theme].textPrimary, subtle)).toBeGreaterThanOrEqual(WCAG_AA_TEXT);
    expect(contrastRatio(carbon[theme].textSecondary, subtle)).toBeGreaterThanOrEqual(WCAG_AA_TEXT);
  });

  it('notice icons on --kp-accent-subtle reach 3:1 (success uses --kp-accent, info uses $support-info)', () => {
    const subtle = t['--kp-accent-subtle'];
    expect(contrastRatio(t['--kp-accent'], subtle)).toBeGreaterThanOrEqual(WCAG_AA_GRAPHICS);
    expect(contrastRatio(carbon[theme].supportInfo, subtle)).toBeGreaterThanOrEqual(WCAG_AA_GRAPHICS);
  });
});

describe('colorScale', () => {
  it('maps series to palette slots in order', () => {
    expect(colorScale('dark', ['upgraded', 'pending'])).toEqual({
      upgraded: paletteSlots.dark[0],
      pending: paletteSlots.dark[1],
    });
  });

  it(`refuses more than ${MAX_SERIES} series`, () => {
    expect(() => colorScale('light', ['a', 'b', 'c', 'd', 'e'])).toThrow(/small multiples/);
  });
});
