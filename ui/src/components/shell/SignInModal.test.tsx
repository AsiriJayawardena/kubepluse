import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { getToken } from '../../api/auth';
import { problem } from '../../test/api';
import { overviewFixture } from '../../test/fixtures';
import { renderRoute, renderWritable } from '../../test/render';

describe('token sign-in', () => {
  it('opens a dialog from the header and signs in without echoing the token', async () => {
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Sign in' }));

    const dialog = await screen.findByRole('dialog', { name: 'Sign in with a dashboard token' });
    const input = within(dialog).getByLabelText('Dashboard token');
    expect(input).toHaveAttribute('type', 'password');
    expect(within(dialog).getByRole('button', { name: 'Sign in' })).toBeDisabled();

    await user.type(input, 'tok-abc');
    await user.click(within(dialog).getByRole('button', { name: 'Sign in' }));

    expect(getToken()).toBe('tok-abc');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Sign in with a dashboard token' })).not.toBeInTheDocument());
    // The header now offers sign out.
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument();
  });

  it('sends the bearer token on API calls after signing in, and refetches', async () => {
    const { user, api } = renderRoute('/');
    await screen.findByText('Kubernetes version');
    const before = api.callsTo('GET', '/api/v1/overview').length;

    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await user.type(await screen.findByLabelText('Dashboard token'), 'tok-abc');
    await user.keyboard('{Enter}');

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/overview').length).toBeGreaterThan(before));
    const last = [...api.mock.calls].reverse().find(([input]) => String(input).includes('/api/v1/overview'));
    expect(new Headers(last?.[1]?.headers).get('Authorization')).toBe('Bearer tok-abc');
  });

  it('on 401 clears the token and prompts again', async () => {
    const { user } = renderRoute('/', {
      api: {
        'GET /api/v1/overview': ({ headers }) =>
          headers.get('Authorization') === 'Bearer good' ? { body: overviewFixture } : problem(401, 'unauthorized', 'a dashboard token is required', 'Unauthorized'),
      },
    });

    const dialog = await screen.findByRole('dialog', { name: 'Sign in with a dashboard token' });
    expect(within(dialog).getByText('Sign in required')).toBeInTheDocument();
    expect(getToken()).toBeNull();

    await user.type(within(dialog).getByLabelText('Dashboard token'), 'bad');
    await user.click(within(dialog).getByRole('button', { name: 'Sign in' }));
    // The wrong token is refused too: cleared, and the dialog is back.
    expect(await screen.findByText('Sign in required')).toBeInTheDocument();
    expect(getToken()).toBeNull();

    const again = await screen.findByRole('dialog', { name: 'Sign in with a dashboard token' });
    await user.type(within(again).getByLabelText('Dashboard token'), 'good');
    await user.click(within(again).getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByText('Kubernetes version')).toBeInTheDocument();
    expect(getToken()).toBe('good');
  });

  it('has Keep me signed in ticked by default, stores the token, and unticked keeps it in memory only', async () => {
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Sign in' }));
    let dialog = await screen.findByRole('dialog', { name: 'Sign in with a dashboard token' });
    const keep = within(dialog).getByRole('checkbox', { name: 'Keep me signed in on this browser' });
    expect(keep).toBeChecked();
    await user.type(within(dialog).getByLabelText('Dashboard token'), 'kept');
    await user.click(within(dialog).getByRole('button', { name: 'Sign in' }));
    expect(window.localStorage.getItem('kubepulse.token')).toBe('kept');

    await user.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(window.localStorage.getItem('kubepulse.token')).toBeNull();
    await user.click(await screen.findByRole('button', { name: 'Sign in' }));
    dialog = await screen.findByRole('dialog', { name: 'Sign in with a dashboard token' });
    await user.click(within(dialog).getByRole('checkbox', { name: 'Keep me signed in on this browser' }));
    await user.type(within(dialog).getByLabelText('Dashboard token'), 'temp');
    await user.click(within(dialog).getByRole('button', { name: 'Sign in' }));
    expect(getToken()).toBe('temp');
    expect(window.localStorage.getItem('kubepulse.token')).toBeNull();
  });

  it('signs out', async () => {
    const { user } = renderRoute('/');
    await user.click(await screen.findByRole('button', { name: 'Sign in' }));
    await user.type(await screen.findByLabelText('Dashboard token'), 'tok');
    await user.keyboard('{Enter}');
    await user.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(getToken()).toBeNull();
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
  });

  it('re-enables write controls after signing in', async () => {
    const { user } = renderWritable('/readiness', { initialWrites: 'disabled' });
    const run = await screen.findByRole('button', { name: /run assessment/i });
    expect(run).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await user.type(await screen.findByLabelText('Dashboard token'), 'tok');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(screen.getByRole('button', { name: /run assessment/i })).toBeEnabled());
  });
});
