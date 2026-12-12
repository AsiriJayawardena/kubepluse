import { HeaderGlobalAction, Menu, MenuItemRadioGroup } from '@carbon/react';
import { Moon, Sun } from '@carbon/icons-react';
import { useRef, useState } from 'react';

import { THEME_CHOICES, type ThemeChoice } from '../../theme/theme';
import { useTheme } from '../../theme/theme-context';

const CHOICE_LABELS: Readonly<Record<ThemeChoice, string>> = {
  dark: 'Dark',
  light: 'Light',
  system: 'System',
};

type Anchor = { x: [number, number]; y: [number, number] };

/**
 * Header global action (moon or sun icon) that opens a menu with Dark, Light and System
 * (docs/specs/ui-design.md, "Themes"). The choice is stored per browser by ThemeProvider.
 */
export function ThemeMenu() {
  const { choice, resolved, setChoice } = useTheme();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const [anchor, setAnchor] = useState<Anchor | null>(null);
  const open = anchor !== null;

  function toggle() {
    if (open) {
      setAnchor(null);
      return;
    }
    const rect = buttonRef.current?.getBoundingClientRect();
    if (!rect) return;
    setAnchor({ x: [rect.left, rect.right], y: [rect.top, rect.bottom] });
  }

  function close() {
    setAnchor(null);
    buttonRef.current?.focus();
  }

  return (
    <>
      <HeaderGlobalAction
        ref={buttonRef}
        aria-label="Theme"
        aria-haspopup="menu"
        aria-expanded={open}
        isActive={open}
        tooltipAlignment="end"
        onClick={toggle}
      >
        {resolved === 'light' ? <Sun size={20} /> : <Moon size={20} />}
      </HeaderGlobalAction>
      <Menu label="Theme" open={open} x={anchor?.x ?? 0} y={anchor?.y ?? 0} onClose={close} size="md">
        <MenuItemRadioGroup
          label="Theme"
          items={[...THEME_CHOICES]}
          selectedItem={choice}
          itemToString={(item) => CHOICE_LABELS[item as ThemeChoice]}
          onChange={(item) => setChoice(item as ThemeChoice)}
        />
      </Menu>
    </>
  );
}
