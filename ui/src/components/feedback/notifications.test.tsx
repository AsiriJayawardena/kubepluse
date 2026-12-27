import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { overviewFixture, ROLLOUT_ID } from '../../test/fixtures';
import { stubAnimations } from '../../test/animations';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { roleForKind } from './kinds';
import { NotificationProvider } from './NotificationProvider';
import { createNotificationStore, MAX_VISIBLE_TOASTS, TOAST_TIMEOUT_MS, type NotifyInput } from './notificationStore';
import { ToastRegion } from './ToastRegion';

vi.setConfig({ testTimeout: 15_000 });

const toast = (kind: NotifyInput['kind'], title: string, extra: Partial<NotifyInput> = {}): NotifyInput => ({
  kind,
  title,
  surface: 'toast',
  ...extra,
});

describe('createNotificationStore', () => {
  it('keeps every notification in the history, newest first, and toasts only toast-surface ones', () => {
    const store = createNotificationStore();
    store.notify(toast('warning', 'A'));
    store.notify({ kind: 'info', title: 'B', surface: 'panel' });
    expect(store.getState().history.map((n) => n.title)).toEqual(['B', 'A']);
    expect(store.getState().toasts.map((n) => n.title)).toEqual(['A']);
  });

  it('skips the toast on the page named by quietOn, but keeps the history', () => {
    const store = createNotificationStore();
    store.setPath('/rollouts/r_1');
    store.notify(toast('error', 'Paused', { quietOn: '/rollouts/r_1' }));
    store.notify(toast('error', 'Paused elsewhere', { quietOn: '/rollouts/r_2' }));
    expect(store.getState().toasts.map((n) => n.title)).toEqual(['Paused elsewhere']);
    expect(store.getState().history).toHaveLength(2);
  });

  it('dismisses a toast and tells subscribers', () => {
    const store = createNotificationStore();
    const listener = vi.fn();
    store.subscribe(listener);
    const id = store.notify(toast('error', 'X'));
    store.dismiss(id);
    store.dismiss('unknown');
    expect(store.getState().toasts).toHaveLength(0);
    expect(listener).toHaveBeenCalledTimes(2);
  });
});

function renderRegion() {
  const store = createNotificationStore();
  const router = createMemoryRouter([{ path: '*', Component: ToastRegion }], { initialEntries: ['/'] });
  render(
    <NotificationProvider store={store}>
      <RouterProvider router={router} />
    </NotificationProvider>,
  );
  return store;
}

describe('ToastRegion', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows at most three toasts, oldest first, with the role of their kind, borderless low-contrast classes and a close button', () => {
    const store = renderRegion();
    act(() => {
      for (const title of ['1', '2', '3', '4']) store.notify(toast('error', title));
    });
    const region = screen.getByRole('region', { name: 'Notifications' });
    const shown = within(region).getAllByRole(roleForKind('error'));
    expect(shown).toHaveLength(MAX_VISIBLE_TOASTS);
    expect(shown.map((t) => t.querySelector('.cds--toast-notification__title')?.textContent)).toEqual(['1', '2', '3']);
    expect(shown[0]).toHaveClass('kp-notice', 'kp-notice--error', 'kp-toast', 'cds--toast-notification--low-contrast');

    fireEvent.click(within(shown[0]!).getByRole('button', { name: /close/i }));
    expect(within(region).getAllByRole('alert').map((t) => t.querySelector('.cds--toast-notification__title')?.textContent)).toEqual(['2', '3', '4']);
  });

  it('counts the ones that wait behind "2 more", which opens the panel and clears the toasts', () => {
    const store = renderRegion();
    act(() => {
      for (const title of ['1', '2', '3', '4', '5']) store.notify(toast('error', title));
    });
    const more = screen.getByRole('button', { name: '2 more notifications: show all' });
    expect(more.closest('[role="status"]')).not.toBeNull();

    fireEvent.click(more);
    expect(store.getState()).toMatchObject({ panelOpen: true, toasts: [], unread: 5 });
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();

    // The panel shows a new one itself.
    act(() => void store.notify(toast('error', '6')));
    expect(store.getState().toasts).toHaveLength(0);
    act(() => store.closePanel());
    expect(store.getState()).toMatchObject({ panelOpen: false, unread: 0 });
  });

  it('shows one at a time on a small screen', () => {
    setViewportWidth(360);
    const store = renderRegion();
    act(() => {
      for (const title of ['1', '2', '3']) store.notify(toast('error', title));
    });
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.getByRole('button', { name: '2 more notifications: show all' })).toBeInTheDocument();
  });

  it('fades a dismissed toast out while the others take its place, and hands on the focus', async () => {
    const { end } = stubAnimations();
    const store = renderRegion();
    act(() => {
      for (const title of ['1', '2']) store.notify(toast('error', title));
    });
    const [first, second] = screen.getAllByRole('alert');
    const close = within(first!).getByRole('button', { name: /close/i });
    close.focus();
    fireEvent.click(close);

    expect(first!.closest('li')).toHaveAttribute('data-kp-leaving');
    expect(within(second!).getByRole('button', { name: /close/i })).toHaveFocus();
    await act(async () => end());
    expect(screen.getAllByRole('alert')).toEqual([second]);
  });

  it('dismisses info after 6 s, pausing while hovered; warnings and errors stay', () => {
    vi.useFakeTimers();
    const store = renderRegion();
    act(() => {
      store.notify(toast('info', 'Assessment completed'));
      store.notify(toast('warning', 'Rollout: investigate'));
    });
    const info = screen.getByRole('status');
    act(() => vi.advanceTimersByTime(TOAST_TIMEOUT_MS / 2));
    fireEvent.mouseEnter(info.closest('li')!);
    act(() => vi.advanceTimersByTime(TOAST_TIMEOUT_MS * 2));
    expect(screen.getByText('Assessment completed')).toBeInTheDocument();
    fireEvent.mouseLeave(info.closest('li')!);
    act(() => vi.advanceTimersByTime(TOAST_TIMEOUT_MS / 2 + 10));
    expect(screen.queryByText('Assessment completed')).toBeNull();
    act(() => vi.advanceTimersByTime(TOAST_TIMEOUT_MS * 10));
    expect(screen.getByText('Rollout: investigate')).toBeInTheDocument();
  });
});

describe('recommendation.changed in the app', () => {
  it('raises an error toast with a link to the rollout on other pages', async () => {
    const { stream, notifications, user, router } = renderRoute('/');
    await screen.findByText(overviewFixture.cluster.version!);
    stream.emit('recommendation.changed', { rollout_id: ROLLOUT_ID, action: 'pause', previous: 'investigate', risk: 0.86 });
    const region = await screen.findByRole('region', { name: 'Notifications' });
    const alert = within(region).getByRole('alert');
    expect(alert).toHaveTextContent('Rollout: pause recommended');
    expect(alert).toHaveClass('kp-notice', 'kp-notice--error', 'kp-toast', 'cds--actionable-notification--low-contrast');
    expect(notifications.getState().history).toHaveLength(1);
    // Never takes focus on its own; its action opens the rollout and dismisses the toast.
    const open = within(alert).getByRole('button', { name: 'Open rollout monitor' });
    expect(open).not.toHaveFocus();
    // No stray tab stops: Carbon's focus sentinels are off for this non-dialog role.
    expect(within(alert).queryByText('Focus sentinel')).toBeNull();
    await user.click(open);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/rollouts/${ROLLOUT_ID}`));
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
  });

  it('shows no toast on that rollout’s own page, where the banner says it', async () => {
    const { stream, notifications } = renderRoute(`/rollouts/${ROLLOUT_ID}`);
    await screen.findByRole('heading', { level: 1, name: 'Rollout 1.23 to 1.24' });
    stream.emit('recommendation.changed', { rollout_id: ROLLOUT_ID, action: 'pause', previous: 'investigate', risk: 0.86 });
    await waitFor(() => expect(notifications.getState().history).toHaveLength(1));
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
    expect(document.querySelector('.kp-banner')).not.toBeNull();
  });

  it('raises a warning toast for investigate, and nothing visible for continue (panel only)', async () => {
    const { stream, notifications } = renderRoute('/');
    await screen.findByText(overviewFixture.cluster.version!);
    stream.emit('recommendation.changed', { rollout_id: ROLLOUT_ID, action: 'continue', previous: 'pause', risk: 0.1 });
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
    stream.emit('recommendation.changed', { rollout_id: ROLLOUT_ID, action: 'investigate', previous: 'continue', risk: 0.66 });
    const region = await screen.findByRole('region', { name: 'Notifications' });
    expect(within(region).getByRole('alert')).toHaveTextContent('Rollout: investigate');
    expect(notifications.getState().history.map((n) => n.kind)).toEqual(['warning', 'info']);
  });
});
