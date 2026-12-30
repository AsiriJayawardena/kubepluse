import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { DURATION } from '../../motion/play';
import { rowMark } from '../../motion/useLiveRows';
import { stubAnimations, type Played } from '../../test/animations';
import { LiveList, type Live } from './LiveList';
import { viewOf } from './viewOf';

const LIVE: Live = { noun: 'incident', view: 'all' };

/** Rows `a`, `b=2` and so on: the part before `=` is the id. */
function Incidents({ rows, live = LIVE }: { rows: readonly string[]; live?: Live | null }) {
  return (
    <>
      <LiveList rows={rows} idOf={(row) => row.split('=')[0]!} live={live ?? undefined}>
        {(shown) => (
          <ul>
            {shown.map(({ item, leaving }) => {
              const id = item.split('=')[0]!;
              return (
                <li key={id} {...rowMark(id, leaving)}>
                  <button>{item}</button>
                </li>
              );
            })}
          </ul>
        )}
      </LiveList>
      <button>elsewhere</button>
    </>
  );
}

const listed = () => screen.queryAllByRole('listitem').map((li) => li.textContent);
const moved = (played: readonly Played[], kind: 'opacity' | 'backgroundColor') =>
  played.filter((p) => p.keyframes[0] && kind in p.keyframes[0]).map((p) => p.element.textContent);
const waiting = () => screen.queryByRole('button', { name: /new incident/ });
/** The check after a move of the reader runs with the next frame. */
const nextFrame = () => act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));

describe('a live list', () => {
  it('lets a new row fade in with a tint; the first rows are no news', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<Incidents rows={['a', 'b']} />);
    expect(played).toHaveLength(0);

    rerender(<Incidents rows={['c', 'a', 'b']} />);
    expect(listed()).toEqual(['c', 'a', 'b']);
    expect(moved(played, 'opacity')).toEqual(['c']);
    expect(moved(played, 'backgroundColor')).toEqual(['c']);
    expect(played.map((p) => p.options.duration)).toEqual([DURATION.row, DURATION.tint]);
  });

  it('moves nothing when more than five come at once', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<Incidents rows={['a']} />);
    rerender(<Incidents rows={['a', 'b', 'c', 'd', 'e', 'f', 'g']} />);

    expect(listed()).toHaveLength(7);
    expect(played).toHaveLength(0);
  });

  it('keeps a row that left until its way out has ended, and greets it again when it returns', async () => {
    const { played, end } = stubAnimations();
    const { rerender } = render(<Incidents rows={['a', 'b', 'c']} />);
    rerender(<Incidents rows={['a', 'c']} />);

    expect(listed()).toEqual(['a', 'b', 'c']);
    expect(screen.getByText('b').parentElement).toHaveAttribute('data-kp-leaving');
    await act(async () => end());
    expect(listed()).toEqual(['a', 'c']);

    rerender(<Incidents rows={['a', 'b', 'c']} />);
    expect(moved(played, 'opacity')).toEqual(['b']);
  });

  it('shows rows of another filter at once: they are no news', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<Incidents rows={['a', 'b']} />);
    rerender(<Incidents rows={['b', 'c']} live={{ ...LIVE, view: 'critical' }} />);

    expect(listed()).toEqual(['b', 'c']);
    expect(played).toHaveLength(0);
  });

  it('is a plain list without `live`', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<Incidents rows={['a', 'b']} live={null} />);
    rerender(<Incidents rows={['b', 'c']} live={null} />);

    expect(listed()).toEqual(['b', 'c']);
    expect(played).toHaveLength(0);
  });
});

describe('new rows while the reader is busy', () => {
  it('wait behind a button, while the rows that are there stay up to date', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<Incidents rows={['a', 'b']} />);
    await user.click(screen.getByRole('button', { name: 'a' }));
    rerender(<Incidents rows={['c', 'a', 'b=2']} />);

    expect(listed()).toEqual(['a', 'b=2']);
    expect(waiting()).toHaveTextContent('1 new incident');
    rerender(<Incidents rows={['d', 'c', 'a', 'b=2']} />);
    expect(waiting()).toHaveTextContent('2 new incidents');

    await user.click(waiting()!);
    expect(listed()).toEqual(['d', 'c', 'a', 'b=2']);
    expect(waiting()).toBeNull();
    // The button that had the focus is gone; the list has it now.
    expect(document.activeElement).toHaveClass('kp-live-list');
  });

  it('come in with the keyboard too: the way to the button is not a way out of the list', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<Incidents rows={['a']} />);
    await user.click(screen.getByRole('button', { name: 'a' }));
    rerender(<Incidents rows={['b', 'a']} />);

    await user.tab({ shift: true });
    await nextFrame();
    expect(waiting()).toHaveFocus();
    expect(listed()).toEqual(['a']);
    await user.keyboard('{Enter}');
    expect(listed()).toEqual(['b', 'a']);
  });

  it('come in when the reader turns to something else', async () => {
    const { rerender } = render(<Incidents rows={['a']} />);
    act(() => screen.getByRole('button', { name: 'a' }).focus());
    rerender(<Incidents rows={['b', 'a']} />);
    expect(listed()).toEqual(['a']);

    act(() => screen.getByRole('button', { name: 'elsewhere' }).focus());
    await nextFrame();
    expect(listed()).toEqual(['b', 'a']);
    expect(waiting()).toBeNull();
  });

  it('wait when the top of the list has gone under the header, until the reader is back there', async () => {
    const { rerender } = render(<Incidents rows={['a']} />);
    let top = -300;
    screen.getByText('a').parentElement!.getClientRects = () => [{ top } as DOMRect] as unknown as DOMRectList;
    rerender(<Incidents rows={['b', 'a']} />);
    expect(waiting()).toBeInTheDocument();

    act(() => void window.dispatchEvent(new Event('scroll')));
    await nextFrame();
    expect(listed()).toEqual(['a']);

    top = 200;
    act(() => void window.dispatchEvent(new Event('scroll')));
    await nextFrame();
    expect(listed()).toEqual(['b', 'a']);
  });
});

describe('viewOf', () => {
  it('changes with the filters, with another page, and while the rows of the last filter still stand there', () => {
    const page = { items: [] };
    const query = (pages: number, isPlaceholderData = false) => ({ data: { pages: Array.from({ length: pages }, () => page) }, isPlaceholderData });
    const views = [viewOf(query(1)), viewOf(query(2)), viewOf(query(1, true)), viewOf(query(1), { kind: 'Node' })];

    expect(new Set(views).size).toBe(4);
    expect(viewOf(query(1), { kind: 'Node' })).toBe(views[3]);
    expect(viewOf({ data: { items: [] }, isPlaceholderData: false })).toBe(views[0]);
  });
});
