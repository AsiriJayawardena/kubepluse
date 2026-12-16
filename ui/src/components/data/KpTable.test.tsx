import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { setViewportWidth } from '../../test/matchMedia';
import { KpTable, type Column } from './KpTable';

interface Row {
  id: string;
  name: string;
  count: number;
}

const ROWS: readonly Row[] = [
  { id: 'a', name: 'alpha', count: 2 },
  { id: 'b', name: 'beta', count: 1 },
];

const COLUMNS: readonly Column<Row>[] = [
  { key: 'name', header: 'Name', render: (r) => r.name, sortValue: (r) => r.name },
  { key: 'count', header: 'Count', render: (r) => String(r.count), sortValue: (r) => r.count, sortLabels: ['lowest first', 'highest first'] },
];

function Things(props: Partial<Parameters<typeof KpTable<Row>>[0]>) {
  return (
    <KpTable<Row>
      label="Things"
      columns={COLUMNS}
      rows={ROWS}
      rowKey={(r) => r.id}
      empty={<p>Nothing</p>}
      cardsBelowMd
      {...props}
    />
  );
}

describe('KpTable responsive modes', () => {
  it('is a sortable table from md up', () => {
    setViewportWidth(1280);
    render(<Things />);
    const table = screen.getByRole('table', { name: 'Things' });
    expect(within(table).getAllByRole('row')).toHaveLength(3);
    expect(screen.queryByRole('list', { name: 'Things' })).toBeNull();
  });

  it('stacks rows as cards below md: the first column titles each card, the rest are label and value rows', () => {
    setViewportWidth(360);
    render(<Things />);
    expect(screen.queryByRole('table')).toBeNull();
    const cards = within(screen.getByRole('list', { name: 'Things' })).getAllByRole('listitem');
    expect(cards).toHaveLength(2);
    expect(cards[0]).toHaveTextContent('alpha');
    expect(within(cards[0]!).getByText('Count')).toBeInTheDocument();
    expect(within(cards[0]!).getByText('2')).toBeInTheDocument();
  });

  it('keeps sorting on small screens through a Sort by menu with plain words', async () => {
    setViewportWidth(360);
    const user = userEvent.setup();
    render(<Things />);
    const sort = screen.getByLabelText('Sort by');
    expect(within(sort).getByRole('option', { name: 'Count, lowest first' })).toBeInTheDocument();

    await user.selectOptions(sort, 'count:ASC');
    const cards = within(screen.getByRole('list', { name: 'Things' })).getAllByRole('listitem');
    expect(cards[0]).toHaveTextContent('beta');
  });

  it('with cardsBelowLg, also uses cards on a tablet (md), and a table from lg', () => {
    setViewportWidth(800);
    const { unmount } = render(<Things cardsBelowMd={false} cardsBelowLg />);
    expect(screen.getByRole('list', { name: 'Things' })).toBeInTheDocument();
    unmount();

    setViewportWidth(1280);
    render(<Things cardsBelowMd={false} cardsBelowLg />);
    expect(screen.getByRole('table', { name: 'Things' })).toBeInTheDocument();
  });

  it('without cardsBelowMd, stays a table (scrolling in its own container) on small screens', () => {
    setViewportWidth(360);
    render(<Things cardsBelowMd={false} />);
    expect(screen.getByRole('table', { name: 'Things' })).toBeInTheDocument();
  });

  it('collapses the toolbar into a Filters disclosure on small screens', async () => {
    setViewportWidth(360);
    const user = userEvent.setup();
    render(<Things toolbar={<label htmlFor="kp-f">Pick</label>} />);
    expect(screen.queryByText('Pick')).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Filters' }));
    expect(screen.getByRole('group', { name: 'Things filters' })).toHaveTextContent('Pick');
    expect(screen.getByRole('button', { name: 'Hide filters' })).toHaveAttribute('aria-expanded', 'true');
  });

  it('switches layout when the viewport crosses md', () => {
    setViewportWidth(1280);
    render(<Things />);
    expect(screen.getByRole('table', { name: 'Things' })).toBeInTheDocument();

    act(() => setViewportWidth(360));
    expect(screen.queryByRole('table')).toBeNull();
    expect(screen.getByRole('list', { name: 'Things' })).toBeInTheDocument();
  });

  it('expands rows that have more to show', async () => {
    setViewportWidth(1280);
    const user = userEvent.setup();
    render(
      <Things
        renderExpanded={(r) => (r.id === 'a' ? <p>More about alpha</p> : null)}
        expandLabel={(r) => `Show ${r.name}`}
      />,
    );
    expect(screen.queryByText('More about alpha')).toBeNull();
    const button = screen.getByRole('button', { name: 'Show alpha' });
    expect(screen.queryByRole('button', { name: 'Show beta' })).toBeNull();

    await user.click(button);
    expect(screen.getByText('More about alpha')).toBeInTheDocument();
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });
});
