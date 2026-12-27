import type { Rect } from './useZoomPan';

export type Direction = 'left' | 'right' | 'up' | 'down';

/** How far apart two stretches are; 0 when they overlap. */
function apart(a: number, aSize: number, b: number, bSize: number): number {
  return Math.max(0, b - (a + aSize), a - (b + bSize));
}

/**
 * The part an arrow key goes to: the nearest one that lies further in that direction, and rather one
 * straight ahead than a nearer one to the side.
 */
export function nextInDirection<T extends { rect: Rect }>(from: Rect, others: readonly T[], direction: Direction): T | null {
  const across = direction === 'up' || direction === 'down';
  const sign = direction === 'right' || direction === 'down' ? 1 : -1;
  let best: { part: T; far: number } | null = null;
  for (const part of others) {
    const { rect } = part;
    const ahead = across ? rect.y + rect.height / 2 - (from.y + from.height / 2) : rect.x + rect.width / 2 - (from.x + from.width / 2);
    if (ahead * sign <= 1) continue;
    const beside = apart(from.x, from.width, rect.x, rect.width);
    const above = apart(from.y, from.height, rect.y, rect.height);
    // What only overlaps, such as a wide heading, is not ahead.
    if (across ? above === 0 : beside === 0) continue;
    const far = across ? above + beside * 3 : beside + above * 3;
    if (best === null || far < best.far) best = { part, far };
  }
  return best?.part ?? null;
}
