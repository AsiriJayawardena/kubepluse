import { act, render, screen } from '@testing-library/react';
import { useRef, type ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import { stubAnimations } from '../test/animations';
import { setReducedMotion } from '../test/matchMedia';
import { LiveValue } from './LiveValue';
import { DURATION } from './play';
import { useGlide } from './useGlide';
import { useLeave, useLeaving, withLeaving, type Shown } from './useLeaving';
import { usePresence } from './usePresence';

const same = (item: string) => item;

function Panel({ open }: { open: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const { present, leaving } = usePresence(open, ref);
  if (!present) return null;
  return (
    <div ref={ref} data-kp-leaving={leaving || undefined}>
      panel
    </div>
  );
}

describe('usePresence', () => {
  it('keeps the part until its way out has ended', async () => {
    const { end } = stubAnimations();
    const { rerender } = render(<Panel open />);
    rerender(<Panel open={false} />);

    expect(screen.getByText('panel')).toHaveAttribute('data-kp-leaving');
    await act(async () => end());
    expect(screen.queryByText('panel')).toBeNull();
  });

  it('comes back when it is opened again on its way out', async () => {
    const { end } = stubAnimations();
    const { rerender } = render(<Panel open />);
    rerender(<Panel open={false} />);
    rerender(<Panel open />);
    await act(async () => end());

    expect(screen.getByText('panel')).not.toHaveAttribute('data-kp-leaving');
  });

  it('is gone at once where nothing moves', () => {
    const { rerender } = render(<Panel open />);
    rerender(<Panel open={false} />);
    expect(screen.queryByText('panel')).toBeNull();
  });
});

describe('withLeaving', () => {
  const here = (...items: string[]): Shown<string>[] => items.map((item) => ({ item, leaving: false }));
  const words = (shown: readonly Shown<string>[]) => shown.map((s) => (s.leaving ? `(${s.item})` : s.item)).join(' ');

  it('keeps one that left behind the item it stood behind', () => {
    expect(words(withLeaving(here('a', 'b', 'c'), ['a', 'c'], same))).toBe('a (b) c');
    expect(words(withLeaving(here('a', 'b', 'c'), ['b', 'c'], same))).toBe('(a) b c');
    expect(words(withLeaving(here('a', 'b', 'c'), ['a'], same))).toBe('a (b) (c)');
    expect(words(withLeaving(here('a', 'b'), ['a', 'c'], same))).toBe('a (b) c');
    expect(words(withLeaving(here('a'), [], same))).toBe('(a)');
  });

  it('keeps those already leaving in place, and takes one back that returns', () => {
    const shown = withLeaving(here('a', 'b', 'c'), ['a', 'c'], same);
    expect(words(withLeaving(shown, ['a'], same))).toBe('a (b) (c)');
    expect(words(withLeaving(shown, ['a', 'b', 'c'], same))).toBe('a b c');
  });

  it('returns the same list when nothing changed', () => {
    const shown = withLeaving(here('a', 'b'), ['a'], same);
    expect(withLeaving(shown, ['a'], same)).toBe(shown);
  });
});

function Item({ name, leaving, gone }: { name: string; leaving: boolean; gone: (id: string) => void }) {
  const ref = useLeave<HTMLLIElement>(name, leaving, gone);
  return (
    <li ref={ref} data-kp-leaving={leaving || undefined}>
      {name}
    </li>
  );
}

function List({ items }: { items: readonly string[] }) {
  const { shown, gone } = useLeaving(items, same);
  return (
    <ul>
      {shown.map(({ item, leaving }) => (
        <Item key={item} name={item} leaving={leaving} gone={gone} />
      ))}
    </ul>
  );
}

const listed = () => screen.queryAllByRole('listitem').map((li) => li.textContent);

describe('useLeaving', () => {
  it('shows an item that left until its way out has ended', async () => {
    const { end } = stubAnimations();
    const { rerender } = render(<List items={['a', 'b', 'c']} />);
    rerender(<List items={['a', 'c']} />);

    expect(listed()).toEqual(['a', 'b', 'c']);
    await act(async () => end());
    expect(listed()).toEqual(['a', 'c']);
  });

  it('drops it at once where nothing moves', () => {
    const { rerender } = render(<List items={['a', 'b', 'c']} />);
    rerender(<List items={['c', 'd']} />);
    expect(listed()).toEqual(['c', 'd']);
  });
});

/** Rows 40 px high, one under the other: jsdom has no layout. */
function Rows({ names, children }: { names: readonly string[]; children?: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useGlide(ref, names.join());
  return (
    <div ref={ref}>
      {names.map((name, i) => (
        <button
          key={name}
          ref={(el) => {
            if (el) Object.defineProperties(el, { offsetTop: { value: i * 40, configurable: true }, offsetLeft: { value: 0, configurable: true } });
          }}
        >
          {name}
        </button>
      ))}
      {children}
    </div>
  );
}

describe('useGlide', () => {
  it('moves what layout moved from its old place, on top of a glide that still runs', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<Rows names={['a', 'b', 'c']} />);
    rerender(<Rows names={['a', 'c']} />);

    expect(played.map((p) => p.element.textContent)).toEqual(['c']);
    expect(played[0]?.keyframes).toEqual([{ transform: 'translate(0px, 40px)' }, { transform: 'translate(0, 0)' }]);
    expect(played[0]?.options).toMatchObject({ duration: DURATION.panel, composite: 'add' });
  });

  it('leaves alone what has focus', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<Rows names={['a', 'b', 'c']} />);
    screen.getByRole('button', { name: 'c' }).focus();
    rerender(<Rows names={['b', 'c']} />);

    expect(played.map((p) => p.element.textContent)).toEqual(['b']);
  });

  it('does not run when the reader asked for less motion', () => {
    const { played } = stubAnimations();
    setReducedMotion(true);
    const { rerender } = render(<Rows names={['a', 'b']} />);
    rerender(<Rows names={['b']} />);

    expect(played).toHaveLength(0);
  });
});

describe('LiveValue', () => {
  it('shows the new value at once and tints it; the first value is no change', () => {
    const { played } = stubAnimations();
    const { rerender } = render(<LiveValue value={null}>none</LiveValue>);
    rerender(<LiveValue value={2}>2 open</LiveValue>);
    expect(played).toHaveLength(0);

    rerender(<LiveValue value={3}>3 open</LiveValue>);
    expect(screen.getByText('3 open')).toBeInTheDocument();
    expect(played).toHaveLength(1);
    expect(played[0]?.options.duration).toBe(DURATION.tint);
    expect(played[0]?.keyframes).toEqual([{ backgroundColor: 'var(--kp-accent-subtle)', offset: 0 }]);

    rerender(<LiveValue value={3}>3 open</LiveValue>);
    expect(played).toHaveLength(1);
  });

  it('has no tint when the reader asked for less motion', () => {
    const { played } = stubAnimations();
    setReducedMotion(true);
    const { rerender } = render(<LiveValue value={1}>1</LiveValue>);
    rerender(<LiveValue value={2}>2</LiveValue>);
    expect(played).toHaveLength(0);
  });
});
