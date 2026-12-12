/**
 * Theme choice, resolution and application (docs/specs/ui-design.md, "Themes").
 * Pure helpers, kept apart from ThemeProvider so main.tsx can apply the theme before the first render.
 */
import { applyKpTokens, type ResolvedTheme } from './tokens';

export type ThemeChoice = 'dark' | 'light' | 'system';

export const THEME_CHOICES: readonly ThemeChoice[] = ['dark', 'light', 'system'];

/** Dark (g100) is the default. */
export const DEFAULT_THEME_CHOICE: ThemeChoice = 'dark';

/** Per-browser storage key. The choice is never sent to the server. */
export const THEME_STORAGE_KEY = 'kubepulse.theme';

export const DARK_SCHEME_QUERY = '(prefers-color-scheme: dark)';

export function isThemeChoice(value: unknown): value is ThemeChoice {
  return value === 'dark' || value === 'light' || value === 'system';
}

/** Reads the stored choice. Storage can throw (privacy modes, blocked storage), so failures fall back to the default. */
export function readStoredChoice(): ThemeChoice {
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY);
    return isThemeChoice(value) ? value : DEFAULT_THEME_CHOICE;
  } catch {
    return DEFAULT_THEME_CHOICE;
  }
}

/** Stores the choice; a storage failure only means the choice is not remembered. */
export function storeChoice(choice: ThemeChoice): void {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, choice);
  } catch {
    // Storage unavailable: keep the in-memory choice only.
  }
}

function darkSchemeQuery(): MediaQueryList | undefined {
  return typeof window.matchMedia === 'function' ? window.matchMedia(DARK_SCHEME_QUERY) : undefined;
}

/** Whether the system prefers a dark scheme. Without matchMedia, assume dark (the default theme). */
export function systemPrefersDark(): boolean {
  return darkSchemeQuery()?.matches ?? true;
}

/** Subscribes to system colour-scheme changes; for useSyncExternalStore. */
export function subscribeToSystemScheme(onChange: () => void): () => void {
  const query = darkSchemeQuery();
  if (!query) return () => {};
  query.addEventListener('change', onChange);
  return () => query.removeEventListener('change', onChange);
}

export function resolveTheme(choice: ThemeChoice, prefersDark: boolean): ResolvedTheme {
  if (choice === 'system') return prefersDark ? 'dark' : 'light';
  return choice;
}

/** Applies a resolved theme to <html>: the data-kp-theme attribute (Carbon tokens) and the --kp-* tokens. */
export function applyTheme(theme: ResolvedTheme, root: HTMLElement = document.documentElement): void {
  root.dataset.kpTheme = theme;
  applyKpTokens(theme, root);
}
