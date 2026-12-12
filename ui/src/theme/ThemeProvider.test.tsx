import { blue40, blue60 } from '@carbon/colors';
import { act, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { setSystemPrefersDark } from '../test/matchMedia';
import { renderRoute } from '../test/render';
import { resolveTheme, THEME_STORAGE_KEY } from './theme';

const root = () => document.documentElement;
const kpAccent = () => root().style.getPropertyValue('--kp-accent');

describe('resolveTheme', () => {
  it('maps choices to themes, following the system for System', () => {
    expect(resolveTheme('dark', false)).toBe('dark');
    expect(resolveTheme('light', true)).toBe('light');
    expect(resolveTheme('system', true)).toBe('dark');
    expect(resolveTheme('system', false)).toBe('light');
  });
});

describe('ThemeProvider', () => {
  it('defaults to dark (g100) with the dark --kp-* tokens', async () => {
    renderRoute('/');
    await screen.findByRole('banner');

    expect(root()).toHaveAttribute('data-kp-theme', 'dark');
    expect(kpAccent()).toBe(blue40);
  });

  it('defaults to dark even when the system prefers light', async () => {
    setSystemPrefersDark(false);
    renderRoute('/');
    await screen.findByRole('banner');

    expect(root()).toHaveAttribute('data-kp-theme', 'dark');
  });

  it('restores a stored Light choice', async () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, 'light');
    renderRoute('/');
    await screen.findByRole('banner');

    expect(root()).toHaveAttribute('data-kp-theme', 'light');
    expect(kpAccent()).toBe(blue60);
  });

  it('ignores an unknown stored value', async () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, 'sepia');
    renderRoute('/');
    await screen.findByRole('banner');

    expect(root()).toHaveAttribute('data-kp-theme', 'dark');
  });

  it('follows the system preference live under System', async () => {
    setSystemPrefersDark(false);
    window.localStorage.setItem(THEME_STORAGE_KEY, 'system');
    renderRoute('/');
    await screen.findByRole('banner');
    expect(root()).toHaveAttribute('data-kp-theme', 'light');

    act(() => setSystemPrefersDark(true));
    expect(root()).toHaveAttribute('data-kp-theme', 'dark');
  });

  it('switches to Light from the header theme menu and stores the choice', async () => {
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Theme' }));
    await user.click(await screen.findByRole('menuitemradio', { name: 'Light' }));

    expect(root()).toHaveAttribute('data-kp-theme', 'light');
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
  });

  it('keeps working when localStorage throws', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage denied');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage denied');
    });
    const { user } = renderRoute('/');
    expect(await screen.findByRole('banner')).toBeInTheDocument();
    expect(root()).toHaveAttribute('data-kp-theme', 'dark');

    await user.click(screen.getByRole('button', { name: 'Theme' }));
    await user.click(await screen.findByRole('menuitemradio', { name: 'Light' }));
    expect(root()).toHaveAttribute('data-kp-theme', 'light');
  });
});
