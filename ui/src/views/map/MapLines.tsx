import { useCallback, useEffect, useLayoutEffect, useState, type RefObject } from 'react';

import type { Columns, Picture } from './mapModel';
import { offsetIn, withData } from './mapMotion';
import type { Line } from './mapRelations';

interface Drawn extends Line {
  d: string;
  /** Where it ends, for the × of a node that would be lost and the dot of the others. */
  end: { x: number; y: number };
}

interface Spot {
  left: number;
  right: number;
  y: number;
  /** In the left lane: lines between two of its cards run beside it. */
  lane: boolean;
}

/** Room between the end of a line and what it points to. */
const GAP = 6;

function spotOf(world: HTMLElement, element: HTMLElement): Spot {
  const { x, y } = offsetIn(world, element);
  const lane = element.dataset.card !== undefined;
  // A line to an app ends at its squares, not at its name.
  const squares = element.parentElement?.dataset.block !== undefined ? element.parentElement.querySelector<HTMLElement>('[data-square]') : null;
  if (squares) {
    const at = offsetIn(world, squares);
    return { left: at.x, right: at.x + squares.offsetWidth, y: at.y + squares.offsetHeight / 2, lane };
  }
  return { left: x, right: x + element.offsetWidth, y: y + element.offsetHeight / 2, lane };
}

function curve(from: Spot, to: Spot): Pick<Drawn, 'd' | 'end'> {
  if (from.lane && to.lane) {
    // Beside the lane, a bow to the left that is wider the further it has to go. It reaches three
    // quarters of `bow`, so it stays inside the 24 px between the lane and the edge of the map.
    const x = Math.min(from.left, to.left);
    const bow = Math.min(26, 16 + Math.abs(to.y - from.y) / 24);
    return { d: `M${x} ${from.y}C${x - bow} ${from.y} ${x - bow} ${to.y} ${x - GAP} ${to.y}`, end: { x: x - GAP, y: to.y } };
  }
  const end = { x: to.left - GAP, y: to.y };
  const reach = Math.max(48, (end.x - from.right) / 2);
  return { d: `M${from.right} ${from.y}C${from.right + reach} ${from.y} ${end.x - reach} ${end.y} ${end.x} ${end.y}`, end };
}

/**
 * The lines of the map: one picture behind the names and squares, hidden from screen readers (the
 * panel's "Connected to" says the same). Measured from layout, so they are right whatever glides.
 */
export function MapLines({ worldRef, picture, lines, columns, svgRef }: { worldRef: RefObject<HTMLElement>; picture: Picture; lines: readonly Line[]; columns: Columns; svgRef: RefObject<SVGSVGElement> }) {
  const [drawn, setDrawn] = useState<readonly Drawn[]>([]);

  const measure = useCallback(() => {
    const root = worldRef.current;
    if (!root) return;
    const spots = new Map<string, Spot | null>();
    const spot = (anchor: string) => {
      const known = spots.get(anchor);
      if (known !== undefined) return known;
      const element = root.querySelector<HTMLElement>(['anchor', 'card', 'square'].map((name) => withData(name, anchor)).join(', '));
      const found = element ? spotOf(root, element) : null;
      spots.set(anchor, found);
      return found;
    };
    setDrawn(
      lines.flatMap((line) => {
        const from = spot(line.from);
        const to = spot(line.to);
        return from && to ? [{ ...line, ...curve(from, to) }] : [];
      }),
    );
  }, [worldRef, lines]);

  // Before the browser paints: the lines belong to this arrangement.
  useLayoutEffect(measure, [measure, picture, columns]);

  // Text that gets its font later, or a name that wraps, moves what a line points to.
  useEffect(() => {
    if (!worldRef.current) return undefined;
    const observer = new ResizeObserver(() => measure());
    observer.observe(worldRef.current);
    return () => observer.disconnect();
  }, [worldRef, measure]);

  return (
    <svg ref={svgRef} className="kp-map__lines" aria-hidden="true">
      {drawn.map((line) => (
        <g key={line.id} className={`kp-map__line kp-map__line--${line.tone}${line.lost ? ' kp-map__line--lost' : ''}`} data-dimmed={line.dim ? '' : undefined}>
          <path d={line.d} />
          {line.lost ? (
            <path className="kp-map__line-end" d={`M${line.end.x - 4} ${line.end.y - 4}l8 8m0 -8l-8 8`} />
          ) : (
            <circle className="kp-map__line-end" cx={line.end.x} cy={line.end.y} r={line.tone === 'quiet' ? 1.5 : 2.5} />
          )}
        </g>
      ))}
    </svg>
  );
}
