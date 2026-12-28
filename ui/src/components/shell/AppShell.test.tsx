import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { handleUnauthorized } from '../../api/auth';
import { overviewFixture } from '../../test/fixtures';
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

describe('when core cannot follow the cluster', () => {
  const behind = { since: '2026-12-28T10:52:07Z', all: true, resources: [] };
  const api = { 'GET /api/v1/overview': { body: { ...overviewFixture, behind } } };

  it('says so on every page, with since when', async () => {
    const { router } = renderRoute('/nodes', { api });
    const main = within(screen.getByRole('main'));
    expect(await main.findByText('Kubernetes does not answer')).toBeInTheDocument();
    expect(main.getByText('The dashboard shows the cluster as it was at 2026-12-28 10:52:07 UTC. KubePulse keeps trying.')).toBeInTheDocument();

    await act(() => router.navigate('/settings'));
    expect(main.getByText('Kubernetes does not answer')).toBeInTheDocument();
    // The map has the same words from its own, newer answer.
    await act(() => router.navigate('/map'));
    await waitFor(() => expect(main.queryByText('Kubernetes does not answer')).not.toBeInTheDocument());
  });

  it('says nothing while core follows it', async () => {
    renderRoute('/');
    await screen.findByText(overviewFixture.cluster.version!);
    expect(screen.queryByText('Kubernetes does not answer')).not.toBeInTheDocument();
  });
});

describe('side nav on large screens', () => {
  it('is expanded, with entries grouped under headings and every page built', async () => {
    renderRoute('/');
    const sideNav = await nav();

    expect(shell()).toHaveClass('kp-shell--nav-expanded');
    for (const heading of ['Monitor', 'Upgrade', 'Investigate', 'System']) {
      expect(within(sideNav).getByRole('heading', { name: heading })).toBeInTheDocument();
    }
    const monitor = within(sideNav).getByRole('list', { name: 'Monitor' });
    expect(within(monitor).getAllByRole('link').map((a) => a.getAttribute('href'))).toEqual(['/', '/map', '/nodes', '/detections', '/timeline']);
    // Workloads is built, so its entry carries no "Soon" description.
    expect(within(sideNav).getByRole('link', { name: 'Workloads' })).not.toHaveAccessibleDescription();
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

  it('slides only when the reader opens or closes it, not when the window changes its size', async () => {
    const { user } = renderRoute('/');
    await nav();
    const wrapper = () => document.querySelector('.kp-shell__nav');
    expect(wrapper()).not.toHaveClass('kp-shell__nav--moved');

    act(() => setViewportWidth(800));
    act(() => setViewportWidth(1280));
    expect(wrapper()).toHaveClass('kp-shell__nav--expanded');
    expect(wrapper()).not.toHaveClass('kp-shell__nav--moved');

    await user.click(screen.getByRole('button', { name: 'Collapse navigation' }));
    await user.click(screen.getByRole('button', { name: 'Expand navigation' }));
    expect(wrapper()).toHaveClass('kp-shell__nav--expanded', 'kp-shell__nav--moved');

    act(() => setViewportWidth(800));
    expect(wrapper()).toHaveClass('kp-shell__nav--rail');
    expect(wrapper()).not.toHaveClass('kp-shell__nav--moved');
  });

  it('describes the badge counts to screen readers, from the overview', async () => {
    renderRoute('/');
    const sideNav = await nav();
    // overviewFixture: 1 critical + 1 medium open findings; 2 detections at investigate or above; 3 open incidents.
    await waitFor(() =>
      expect(within(sideNav).getByRole('link', { name: 'Upgrade readiness' })).toHaveAccessibleDescription('2 open findings'),
    );
    expect(within(sideNav).getByRole('link', { name: 'Detections' })).toHaveAccessibleDescription(
      '2 detections at investigate or above in the last 24 hours',
    );
    expect(within(sideNav).getByRole('link', { name: 'Incidents' })).toHaveAccessibleDescription('3 open incidents');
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

  it('is a modal dialog with the page behind it inert, and the page is live again once it closes', async () => {
    setViewportWidth(360);
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Open navigation' }));

    const dialog = screen.getByRole('dialog', { name: 'Navigation' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(within(dialog).getByRole('navigation', { name: 'Side navigation' })).toBeInTheDocument();
    expect(document.querySelector('.kp-shell__content')).toHaveAttribute('inert');
    expect(screen.getByRole('banner', { name: 'KubePulse' })).toHaveAttribute('inert');
    expect(dialog).not.toHaveAttribute('inert');

    await user.keyboard('{Escape}');
    expect(document.querySelector('.kp-shell__content')).not.toHaveAttribute('inert');
    expect(screen.getByRole('banner', { name: 'KubePulse' })).not.toHaveAttribute('inert');
    expect(screen.queryByRole('dialog', { name: 'Navigation' })).toBeNull();
  });

  it('is not a dialog or inert where the nav sits beside the page', async () => {
    renderRoute('/');
    await nav();
    expect(screen.queryByRole('dialog', { name: 'Navigation' })).toBeNull();
    expect(document.querySelector('.kp-shell__content')).not.toHaveAttribute('inert');
  });

  it('leaves the keyboard to a modal opened over the drawer: focus stays in it and Escape closes only it', async () => {
    setViewportWidth(360);
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Open navigation' }));
    await waitFor(() => expect(within(screen.getByRole('navigation', { name: 'Side navigation' })).getByRole('link', { name: 'Overview' })).toHaveFocus());

    // A 401 opens the sign-in dialog while the drawer is open.
    act(() => handleUnauthorized());
    const modal = await screen.findByRole('dialog', { name: 'Sign in with a dashboard token' });
    const input = within(modal).getByLabelText('Dashboard token');
    await waitFor(() => expect(input).toHaveFocus());
    // The nav is inert while the modal is over it.
    expect(screen.getByRole('dialog', { name: 'Navigation', hidden: true })).toHaveAttribute('inert');

    // Tab is not pulled into the nav.
    await user.tab();
    await user.tab({ shift: true });
    expect(screen.getByRole('dialog', { name: 'Navigation', hidden: true }).contains(document.activeElement)).toBe(false);
    expect(modal.contains(document.activeElement)).toBe(true);

    // Escape closes the modal only; the drawer stays open.
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Sign in with a dashboard token' })).toBeNull());
    expect(shell()).toHaveClass('kp-shell--nav-drawer');
    expect(screen.getByRole('dialog', { name: 'Navigation' })).not.toHaveAttribute('inert');

    // A second Escape closes the drawer.
    await user.keyboard('{Escape}');
    expect(shell()).toHaveClass('kp-shell--nav-hidden');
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
