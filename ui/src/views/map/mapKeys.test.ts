import { describe, expect, it } from 'vitest';

import { nextInDirection } from './mapKeys';

const at = (name: string, x: number, y: number, width = 26, height = 26) => ({ name, rect: { x, y, width, height } });

describe('nextInDirection', () => {
  const square = at('from', 100, 100);
  const go = (others: ReturnType<typeof at>[], direction: 'left' | 'right' | 'up' | 'down') => nextInDirection(square.rect, others, direction)?.name;

  it('takes the nearest part that lies that way', () => {
    const others = [at('next', 130, 100), at('second', 160, 100), at('below', 100, 160), at('before', 70, 100)];
    expect(go(others, 'right')).toBe('next');
    expect(go(others, 'left')).toBe('before');
    expect(go(others, 'down')).toBe('below');
    expect(go(others, 'up')).toBeUndefined();
  });

  it('rather goes straight ahead than to a nearer one at the side', () => {
    expect(go([at('ahead', 220, 100), at('beside', 150, 180)], 'right')).toBe('ahead');
  });

  it('does not take a wide heading above it for a neighbour to the side', () => {
    expect(go([at('heading', 90, 20, 352, 64)], 'right')).toBeUndefined();
    expect(go([at('heading', 90, 20, 352, 64)], 'up')).toBe('heading');
  });
});
