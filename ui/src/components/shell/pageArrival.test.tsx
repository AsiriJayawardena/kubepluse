import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { stubAnimations } from '../../test/animations';
import { setReducedMotion } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { DURATION } from '../../motion/play';

function scrollBy(y: number) {
  act(() => {
    window.scrollTo(0, y);
    window.dispatchEvent(new Event('scroll'));
  });
}

async function follow(user: ReturnType<typeof renderRoute>['user'], name: string) {
  await user.click(within(await screen.findByRole('navigation', { name: 'Side navigation' })).getByRole('link', { name }));
}

const title = (name: string) => screen.findByRole('heading', { level: 1, name });

describe('moving between pages', () => {
  it('opens a followed link at the top, fades it in and gives its title the focus', async () => {
    const { played } = stubAnimations();
    const { user } = renderRoute('/');
    await title('Cluster overview');
    expect(document.body).toHaveFocus();
    scrollBy(400);

    await follow(user, 'Nodes');

    expect(await title('Nodes')).toHaveFocus();
    expect(window.scrollY).toBe(0);
    const fades = played.filter((p) => p.keyframes[0]?.opacity === 0);
    expect(fades).toHaveLength(1);
    expect(fades[0]?.element).toHaveAttribute('id', 'main-content');
    expect(fades[0]?.options.duration).toBe(DURATION.page);
  });

  it('returns to the old position on back, without a fade', async () => {
    const { played } = stubAnimations();
    const { user, router } = renderRoute('/');
    await title('Cluster overview');
    scrollBy(400);
    await follow(user, 'Nodes');
    await title('Nodes');
    scrollBy(120);
    const before = played.length;

    await act(async () => router.navigate(-1));
    await title('Cluster overview');
    expect(window.scrollY).toBe(400);

    await act(async () => router.navigate(1));
    expect(await title('Nodes')).toHaveFocus();
    expect(window.scrollY).toBe(120);
    expect(played.slice(before).filter((p) => p.keyframes[0]?.opacity === 0)).toHaveLength(0);
  });

  it('does not fade when the reader asked for less motion', async () => {
    const { played } = stubAnimations();
    setReducedMotion(true);
    const { user } = renderRoute('/');
    await follow(user, 'Nodes');
    expect(await title('Nodes')).toHaveFocus();
    expect(played).toHaveLength(0);
  });

  it('moves nothing when only a filter in the address changes', async () => {
    const { router } = renderRoute('/incidents');
    await title('Incidents');
    scrollBy(300);
    const focused = document.activeElement;

    await act(async () => router.navigate('/incidents?severity=critical', { replace: true }));
    expect(window.scrollY).toBe(300);
    expect(document.activeElement).toBe(focused);
  });

  it('gives the focus to the heading of a linked section, also when it appears after its data', async () => {
    const { router } = renderRoute('/');
    await title('Cluster overview');
    await act(async () => router.navigate('/settings#configuration'));
    await waitFor(() => expect(document.querySelector('#configuration h2')).toHaveFocus());
  });
});
