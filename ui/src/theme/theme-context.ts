import { createContext, useContext } from 'react';

import type { ThemeChoice } from './theme';
import type { CarbonThemeName, ResolvedTheme } from './tokens';

export interface ThemeContextValue {
  /** What the user picked: Dark, Light or System. */
  choice: ThemeChoice;
  /** What is applied after resolving System. */
  resolved: ResolvedTheme;
  /** Carbon theme name for Carbon Charts' `theme` option. */
  carbonTheme: CarbonThemeName;
  setChoice: (choice: ThemeChoice) => void;
}

export const ThemeContext = createContext<ThemeContextValue | null>(null);

export function useTheme(): ThemeContextValue {
  const value = useContext(ThemeContext);
  if (!value) throw new Error('useTheme must be used inside <ThemeProvider>.');
  return value;
}
