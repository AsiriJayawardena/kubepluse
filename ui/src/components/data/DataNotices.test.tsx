import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { problem, type Reply } from '../../test/api';
import { assessmentFixture } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

const list = { items: [assessmentFixture], next_cursor: null };

describe('DataNotices', () => {
  it('offers to try again after a load error, and shows the data when that works', async () => {
    let reply: Reply = problem(503, null, 'the store is locked');
    const { user } = renderRoute('/readiness', { api: { 'GET /api/v1/assessments': () => reply } });
    const notice = (await screen.findByText('Could not load the assessments')).closest('[role="alert"]');
    expect(notice).toHaveTextContent('the store is locked');

    reply = { body: list };
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('table', { name: 'Assessments' })).toBeInTheDocument();
    expect(screen.queryByText('Could not load the assessments')).not.toBeInTheDocument();
  });

  it('keeps the earlier data in view when a refresh fails, says how old it is, and offers to try again', async () => {
    let reply: Reply = { body: list };
    const { user, queryClient } = renderRoute('/readiness', { api: { 'GET /api/v1/assessments': () => reply } });
    await screen.findByRole('table', { name: 'Assessments' });

    reply = problem(503, null, 'the store is locked');
    await queryClient.refetchQueries({ queryKey: ['assessments'] });
    const stale = (await screen.findByText('Showing stale data')).closest('[role="alert"]');
    expect(stale).toHaveTextContent(/Refreshing the assessments failed .* Last updated .* UTC\./);
    expect(screen.getByRole('table', { name: 'Assessments' })).toBeInTheDocument();

    reply = { body: list };
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.queryByText('Showing stale data')).not.toBeInTheDocument());
  });
});
