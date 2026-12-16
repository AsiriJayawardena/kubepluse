import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { navMode, SIDE_NAV_STORAGE_KEY } from './nav';

function shell(): HTMLElement {
  const element = document.querySelector<HTMLElement>('.kp-shell');
  if (!element) throw new Error('no shell');
  return element;
}

async function nav(): Promise<HTMLElement> {
  return screen.findByRole('navigation', { name: 'Side navigation' });
}

describe('navMode', () => {
  it.each([
    ['lg', false, false, 'expanded'],
    ['lg', true, false, 'rail'],
    ['lg', true, true, 'rail'],
    ['md', false, false, 'rail'],
    ['md', false, true, 'rail-overlay'],
    ['sm', false, false, 'hidden'],
    ['sm', true, true, 'drawer'],
  ] as const)('%s, rail preferred %s, open %s → %s', (bp, rail, open, mode) => {
    expect(navMode(bp, rail, open)).toBe(mode);
  });
});

describe('side nav on large screens', () => {
  it('is expanded, with entries grouped under headings and unbuilt pages marked Soon', async () => {
    renderRoute('/');
    const sideNav = await nav();

    expect(shell()).toHaveClass('kp-shell--nav-expanded');
    for (const heading of ['Monitor', 'Upgrade', 'Investigate', 'System']) {
      expect(within(sideNav).getByRole('heading', { name: heading })).toBeInTheDocument();
    }
    const monitor = within(sideNav).getByRole('list', { name: 'Monitor' });
    expect(within(monitor).getAllByRole('link').map((a) => a.getAttribute('href'))).toEqual(['/', '/nodes', '/detections', '/timeline']);
    // A page that isn't built keeps its entry; its name stays the label, "Soon" is the description.
    expect(within(sideNav).getByRole('link', { name: 'Rollouts' })).toHaveAccessibleDescription('Not built yet');
    expect(within(sideNav).getByRole('link', { name: 'Nodes' })).not.toHaveAccessibleDescription();
  });

  it('collapses to an icon rail and remembers the choice in this browser', async () => {
    const first = renderRoute('/');
    await first.user.click(await screen.findByRole('button', { name: 'Collapse navigation' }));

    expect(shell()).toHaveClass('kp-shell--nav-rail');
    expect(document.querySelector('.kp-shell__content')).toHaveClass('kp-shell__content--rail');
    expect(window.localStorage.getItem(SIDE_NAV_STORAGE_KEY)).toBe('rail');
    first.unmount();

    const second = renderRoute('/');
    const expand = await screen.findByRole('button', { name: 'Expand navigation' });
    expect(shell()).toHaveClass('kp-shell--nav-rail');
    await second.user.click(expand);
    expect(shell()).toHaveClass('kp-shell--nav-expanded');
    expect(window.localStorage.getItem(SIDE_NAV_STORAGE_KEY)).toBe('expanded');
  });

  it('describes the badge counts to screen readers, from the overview', async () => {
    renderRoute('/');
    const sideNav = await nav();
    // overviewFixture: 1 critical + 1 medium open findings; 2 detections at investigate or above.
    await waitFor(() =>
      expect(within(sideNav).getByRole('link', { name: 'Upgrade readiness' })).toHaveAccessibleDescription('2 open findings'),
    );
    expect(within(sideNav).getByRole('link', { name: 'Detections' })).toHaveAccessibleDescription(
      '2 detections at investigate or above in the last 24 hours',
    );
  });
});

describe('side nav on medium screens', () => {
  it('is a rail that opens over the content, traps focus, closes on Escape and returns focus', async () => {
    setViewportWidth(800);
    const { user } = renderRoute('/');
    const toggle = await screen.findByRole('button', { name: 'Expand navigation' });
    expect(shell()).toHaveClass('kp-shell--nav-rail');
    expect(screen.queryByRole('button', { name: 'Open navigation' })).toBeNull();

    await user.click(toggle);
    expect(shell()).toHaveClass('kp-shell--nav-rail-overlay');
    const sideNav = await nav();
    await waitFor(() => expect(within(sideNav).getByRole('link', { name: 'Overview' })).toHaveFocus());

    await user.keyboard('{Escape}');
    expect(shell()).toHaveClass('kp-shell--nav-rail');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Expand navigation' })).toHaveFocus());
  });
});

describe('side nav on small screens', () => {
  it('is hidden behind the header menu button and opens as a drawer that traps focus', async () => {
    setViewportWidth(360);
    const { user } = renderRoute('/');
    const menu = await screen.findByRole('button', { name: 'Open navigation' });
    expect(shell()).toHaveClass('kp-shell--nav-hidden');
    expect(document.querySelector('.kp-shell__content')).toHaveClass('kp-shell__content--hidden');

    await user.click(menu);
    expect(shell()).toHaveClass('kp-shell--nav-drawer');
    const sideNav = await nav();
    const first = within(sideNav).getByRole('link', { name: 'Overview' });
    const last = within(sideNav).getByRole('button', { name: 'Close navigation' });
    await waitFor(() => expect(first).toHaveFocus());

    // Tab from the last control wraps to the first, and Shift+Tab from the first to the last.
    last.focus();
    await user.tab();
    expect(first).toHaveFocus();
    await user.tab({ shift: true });
    expect(last).toHaveFocus();
  });

  it('closes on a scrim click and returns focus to the menu button', async () => {
    setViewportWidth(360);
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Open navigation' }));
    expect(shell()).toHaveClass('kp-shell--nav-drawer');

    const scrim = document.querySelector<HTMLElement>('.cds--side-nav__overlay');
    if (!scrim) throw new Error('no scrim');
    await user.click(scrim);

    expect(shell()).toHaveClass('kp-shell--nav-hidden');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Open navigation' })).toHaveFocus());
  });

  it('closes when a link is followed', async () => {
    setViewportWidth(360);
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Open navigation' }));
    const sideNav = await nav();

    await user.click(within(sideNav).getByRole('link', { name: 'Nodes' }));

    expect(await screen.findByRole('heading', { level: 1, name: 'Nodes' })).toBeInTheDocument();
    expect(shell()).toHaveClass('kp-shell--nav-hidden');
  });

  it('keeps the live indicator, theme and sign-in in the header, the indicator as its icon', async () => {
    setViewportWidth(360);
    renderRoute('/');
    const header = await screen.findByRole('banner', { name: 'KubePulse' });
    expect(within(header).getByRole('status', { name: /Live updates/ })).toHaveClass('kp-live--compact');
    expect(within(header).getByRole('button', { name: 'Theme' })).toBeInTheDocument();
    expect(within(header).getByRole('button', { name: 'Sign in' })).toBeInTheDocument();
  });
});
