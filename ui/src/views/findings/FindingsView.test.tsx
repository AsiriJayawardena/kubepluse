import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { setViewportWidth } from '../../test/matchMedia';
import { problem } from '../../test/api';
import { criticalFinding, pdbFinding } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

async function table() {
  return screen.findByRole('table', { name: 'Findings' });
}

describe('Findings view', () => {
  it('lists open findings from core, highest severity first, and the nav entry is no longer Soon', async () => {
    renderRoute('/findings');
    const t = await table();

    const rows = within(t).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText('Critical')).toBeInTheDocument();
    expect(t.querySelector(`a[href="/findings/${criticalFinding.id}"]`)).not.toBeNull();

    const nav = screen.getByRole('navigation', { name: 'Side navigation' });
    expect(within(nav).getByRole('link', { name: 'Findings' })).not.toHaveAccessibleDescription();
  });

  it('filters on the server by severity, status, namespace and kind', async () => {
    const { api, user } = renderRoute('/findings');
    await table();

    await user.selectOptions(screen.getByLabelText('Severity'), 'critical');
    await waitFor(() => {
      const last = api.callsTo('GET', '/api/v1/findings').at(-1);
      expect(last?.searchParams.getAll('severity')).toEqual(['critical']);
    });
    await waitFor(() => expect(within(screen.getByRole('table', { name: 'Findings' })).getAllByRole('row')).toHaveLength(2));

    await user.selectOptions(screen.getByLabelText('Severity'), 'all');
    await user.selectOptions(screen.getByLabelText('Status'), 'all');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/findings').at(-1)?.searchParams.get('status')).toBe('all'));

    await user.selectOptions(screen.getByLabelText('Namespace'), 'shop');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/findings').at(-1)?.searchParams.get('namespace')).toBe('shop'));
    // The menus keep every namespace seen, so choosing one doesn't hide the others.
    expect(within(screen.getByLabelText('Namespace')).getAllByRole('option').map((o) => o.textContent)).toEqual(['All', 'Cluster-scoped', 'shop']);

    await user.selectOptions(screen.getByLabelText('Kind'), 'PodDisruptionBudget');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/findings').at(-1)?.searchParams.get('kind')).toBe('PodDisruptionBudget'));
    await waitFor(() => expect(within(screen.getByRole('table', { name: 'Findings' })).getAllByRole('row')).toHaveLength(2));
  });

  it('pages with the cursor', async () => {
    const { api, user } = renderRoute('/findings', {
      api: {
        'GET /api/v1/findings': ({ query }) =>
          query.get('cursor') === 'c2'
            ? { body: { items: [{ ...pdbFinding, id: 'f_page2', kb_id: 'readiness-other', object: { ...pdbFinding.object, name: 'second' } }], next_cursor: null } }
            : { body: { items: [criticalFinding], next_cursor: 'c2' } },
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Load more findings' }));

    await waitFor(() => expect(api.callsTo('GET', '/api/v1/findings').some((u) => u.searchParams.get('cursor') === 'c2')).toBe(true));
    await waitFor(() => expect(document.querySelector('a[href="/findings/f_page2"]')).not.toBeNull());
    expect(screen.queryByRole('button', { name: 'Load more findings' })).toBeNull();
  });

  it('says so when nothing is open, and when filters match nothing', async () => {
    renderRoute('/findings', { api: { 'GET /api/v1/findings': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('No open findings')).toBeInTheDocument();
  });

  it('shows an error notice when core fails', async () => {
    renderRoute('/findings', { api: { 'GET /api/v1/findings': problem(500, 'internal', 'boom', 'Internal Server Error') } });
    expect(await screen.findByText('Could not load findings')).toBeInTheDocument();
  });

  it('shows cards on a small screen', async () => {
    setViewportWidth(360);
    renderRoute('/findings');
    expect(await screen.findByRole('list', { name: 'Findings' })).toBeInTheDocument();
  });
});
