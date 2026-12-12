import { useCallback, useLayoutEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';

import {
  applyTheme,
  readStoredChoice,
  resolveTheme,
  storeChoice,
  subscribeToSystemScheme,
  systemPrefersDark,
  type ThemeChoice,
} from './theme';
import { ThemeContext, type ThemeContextValue } from './theme-context';
import { carbonThemeFor } from './tokens';

export interface ThemeProviderProps {
  children: ReactNode;
  /** Overrides the stored choice (tests, /__design). */
  initialChoice?: ThemeChoice;
}

/**
 * Resolves Dark, Light or System and applies it to <html> (data-kp-theme plus the --kp-* tokens).
 * Theme CSS lives in themes.scss: g100 on :root, g10 under [data-kp-theme='light'].
 */
export function ThemeProvider({ children, initialChoice }: ThemeProviderProps) {
  const [choice, setChoiceState] = useState<ThemeChoice>(() => initialChoice ?? readStoredChoice());
  const prefersDark = useSyncExternalStore(subscribeToSystemScheme, systemPrefersDark, () => true);
  const resolved = resolveTheme(choice, prefersDark);

  // Layout effect: the attribute changes before the browser paints.
  useLayoutEffect(() => {
    applyTheme(resolved);
  }, [resolved]);

  const setChoice = useCallback((next: ThemeChoice) => {
    setChoiceState(next);
    storeChoice(next);
  }, []);

  const value = useMemo<ThemeContextValue>(
    () => ({ choice, resolved, carbonTheme: carbonThemeFor[resolved], setChoice }),
    [choice, resolved, setChoice],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}
