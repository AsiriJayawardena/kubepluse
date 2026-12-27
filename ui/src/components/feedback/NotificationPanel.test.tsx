import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { overviewFixture } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

const incident = {
  id: 'i_1',
  type: 'image-pull',
  severity: 'critical',
  entity_kind: 'workload',
  entity: 'apps/Deployment/shop/web',
  opened_at: '2026-12-27T10:00:00Z',
  reopened: false,
};

async function setup(path = '/') {
  const view = renderRoute(path);
  await screen.findByText(overviewFixture.cluster.version!);
  return { ...view, bell: screen.getByRole('button', { name: 'Notifications' }) };
}

const panel = () => screen.findByRole('region', { name: 'Notification panel' });

describe('the bell and its panel', () => {
  it('shows how many are new, and lists them with the last 24 hours when it opens', async () => {
    const { stream, user, bell } = await setup();
    stream.emit('agent.silent', { node: 'worker-2', lease_age_seconds: 95 });
    await waitFor(() => expect(bell).toHaveAccessibleName('Notifications, 1 new'));
    expect(bell.querySelector('.kp-bell__dot')).not.toBeNull();

    await user.click(bell);
    const opened = await panel();
    await waitFor(() => expect(within(opened).getByRole('heading', { level: 2, name: 'Notifications' })).toHaveFocus());
    const entry = within(opened).getByRole('link', { name: 'The agent on worker-2 went silent' }).closest('li');
    expect(entry).toHaveTextContent(/, new/);
    expect(within(entry!).getByLabelText('Warning')).toBeInTheDocument();
    // From core's timeline (test/fixtures.ts).
    await waitFor(() => expect(within(opened).getAllByRole('listitem').length).toBeGreaterThan(1));
    expect(bell).toHaveAttribute('aria-expanded', 'true');
    expect(bell).toHaveAccessibleName('Notifications');
  });

  it('shows one that arrives while it is open, without a toast; closed, everything is read', async () => {
    const { stream, user, bell } = await setup();
    await user.click(bell);
    const opened = await panel();
    stream.emit('incident.opened', incident);
    expect(await within(opened).findByRole('link', { name: /^Critical incident/ })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('region', { name: 'Notification panel' })).toBeNull();
    expect(bell).toHaveFocus();
    expect(bell).toHaveAccessibleName('Notifications');
  });

  it('filters by kind', async () => {
    const { stream, user, bell } = await setup();
    stream.emit('agent.silent', { node: 'worker-2', lease_age_seconds: 95 });
    await user.click(bell);
    const opened = await panel();
    await user.selectOptions(within(opened).getByLabelText('Kind'), 'Other');
    expect(within(opened).getAllByRole('listitem')).toHaveLength(1);
    await user.selectOptions(within(opened).getByLabelText('Severity'), 'Errors');
    expect(within(opened).getByText('Nothing matches')).toBeInTheDocument();
  });

  it('closes when a notification is followed, and the page takes the focus', async () => {
    const { stream, user, bell, router } = await setup();
    stream.emit('agent.silent', { node: 'worker-2', lease_age_seconds: 95 });
    await user.click(bell);
    await user.click(within(await panel()).getByRole('link', { name: 'The agent on worker-2 went silent' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/nodes/worker-2'));
    expect(screen.queryByRole('region', { name: 'Notification panel' })).toBeNull();
    expect(document.activeElement?.closest('#main-content')).not.toBeNull();
  });

  it('closes on a click elsewhere', async () => {
    const { user, bell } = await setup();
    await user.click(bell);
    await panel();
    await user.click(screen.getByRole('heading', { level: 1 }));
    expect(screen.queryByRole('region', { name: 'Notification panel' })).toBeNull();
    // The bell opens and closes it too.
    await user.click(bell);
    await panel();
    await user.click(bell);
    await act(async () => {});
    expect(screen.queryByRole('region', { name: 'Notification panel' })).toBeNull();
  });
});
