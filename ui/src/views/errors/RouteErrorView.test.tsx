import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { reloadPage } from '../../lib/reload';
import { RouteErrorView } from './RouteErrorView';

vi.mock('../../lib/reload', () => ({ reloadPage: vi.fn() }));

function renderFailing(error: Error) {
  const router = createMemoryRouter([
    { path: '/', ErrorBoundary: RouteErrorView, lazy: () => Promise.reject(error) },
  ]);
  render(<RouterProvider router={router} />);
}

beforeEach(() => {
  vi.mocked(reloadPage).mockClear();
  // React and the router log the error they hand to the boundary.
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('RouteErrorView', () => {
  it.each([
    ['Chrome', 'Failed to fetch dynamically imported module: http://x/assets/MapView-abc.js'],
    ['Firefox', 'error loading dynamically imported module: http://x/assets/MapView-abc.js'],
    ['Safari', 'Importing a module script failed.'],
    ['Vite', 'Unable to preload CSS for /assets/MapView-abc.css'],
  ])('says KubePulse was updated when a page file is gone but core answers (%s)', async (_browser, message) => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('<!doctype html>', { status: 200 })));
    renderFailing(new TypeError(message));
    expect(await screen.findByRole('heading', { level: 1, name: 'KubePulse was updated' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }));
    expect(reloadPage).toHaveBeenCalledTimes(1);
  });

  it('does not claim an update when nothing answers', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('Failed to fetch'))));
    renderFailing(new TypeError('Failed to fetch dynamically imported module: http://x/a.js'));
    expect(await screen.findByText('KubePulse does not answer')).toBeInTheDocument();
    expect(screen.queryByText('KubePulse was updated')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(reloadPage).toHaveBeenCalledTimes(1);
  });

  it('shows any other error with its message, "Try again" and a way out', async () => {
    renderFailing(new Error('boom'));
    expect(await screen.findByRole('heading', { level: 1, name: 'Something went wrong' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('boom');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Go to the cluster overview' })).toHaveAttribute('href', '/');
  });
});
