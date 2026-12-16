import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { renderRoute } from '../../test/render';
import { NAV_ITEMS } from './nav';

describe('AppHeader', () => {
  it('names the product exactly "KubePulse", with no IBM prefix', async () => {
    renderRoute('/');
    const header = await screen.findByRole('banner', { name: 'KubePulse' });
    const name = within(header).getByRole('link', { name: 'KubePulse' });

    expect(name).toHaveClass('cds--header__name');
    expect(name.textContent).toBe('KubePulse');
    expect(name.querySelector('.cds--header__name--prefix')).toBeNull();
    expect(header).not.toHaveTextContent(/IBM/);
  });

  it('lists the side-nav entries in the order the spec gives', async () => {
    renderRoute('/');
    const nav = await screen.findByRole('navigation', { name: 'Side navigation' });
    // The label only: "Soon" tags and counts sit beside it, outside the link's name.
    const labels = within(nav)
      .getAllByRole('link')
      .map((link) => link.querySelector('.kp-nav__label')?.textContent);

    expect(labels).toEqual(NAV_ITEMS.map((item) => item.label));
    for (const item of NAV_ITEMS) expect(within(nav).getByRole('link', { name: item.label })).toHaveAttribute('href', item.to);
  });

  it('marks the side-nav entry for the current section, detail routes included', async () => {
    renderRoute('/nodes/worker-1');
    const nav = await screen.findByRole('navigation', { name: 'Side navigation' });

    expect(within(nav).getByRole('link', { name: 'Nodes' })).toHaveAttribute('aria-current', 'page');
    expect(within(nav).getByRole('link', { name: 'Overview' })).not.toHaveAttribute('aria-current');
  });
});
