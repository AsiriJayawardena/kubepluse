import { fireEvent, render } from '@testing-library/react';
import { useRef } from 'react';
import { beforeEach, describe, expect, it } from 'vitest';

import { stubAnimations } from '../../test/animations';
import { stubMapLayout } from '../../test/mapLayout';
import { fitTo, revealIn, useZoomPan, ZOOM, zoomAt, type ZoomPan } from './useZoomPan';

const ROOM = { width: 1000, height: 600 };

describe('where the picture stands', () => {
  it('zooms at the pointer: the point under it stays where it is', () => {
    const before = { x: 40, y: 24, k: 0.8 };
    const after = zoomAt(before, 1.5, 300, 200);
    expect(after.k).toBeCloseTo(1.2);
    // The point of the picture that was at 300, 200.
    const point = { x: (300 - before.x) / before.k, y: (200 - before.y) / before.k };
    expect(point.x * after.k + after.x).toBeCloseTo(300);
    expect(point.y * after.k + after.y).toBeCloseTo(200);
  });

  it('zooms from 30% to 240%', () => {
    expect(zoomAt({ x: 0, y: 0, k: 1 }, 100, 0, 0).k).toBe(ZOOM.max);
    expect(zoomAt({ x: 0, y: 0, k: 1 }, 0.001, 0, 0).k).toBe(ZOOM.min);
    expect([ZOOM.min, ZOOM.max]).toEqual([0.3, 2.4]);
  });

  it('fits the whole picture, or its start when it is too large for that', () => {
    const whole = fitTo({ width: 2000, height: 900 }, ROOM);
    expect(whole.x).toBeGreaterThan(0);
    expect(whole.x + 2000 * whole.k).toBeLessThan(ROOM.width);
    expect(whole.y + 900 * whole.k).toBeLessThan(ROOM.height);
    expect(fitTo({ width: 9000, height: 9000 }, ROOM)).toEqual({ x: 24, y: 24, k: ZOOM.min });
    // A small cluster is not blown up.
    expect(fitTo({ width: 200, height: 100 }, ROOM).k).toBe(ZOOM.fit);
  });

  it('brings a part into view by the shortest way, and leaves alone what is in view', () => {
    const now = { x: 0, y: 0, k: 1 };
    expect(revealIn(now, { x: 100, y: 100, width: 26, height: 26 }, ROOM)).toEqual(now);
    expect(revealIn(now, { x: 1200, y: 100, width: 26, height: 26 }, ROOM)).toEqual({ x: 1000 - 1200 - 26 - 24, y: 0, k: 1 });
    expect(revealIn(now, { x: -50, y: 100, width: 26, height: 26 }, ROOM)).toEqual({ x: 74, y: 0, k: 1 });
    // Larger than the room: its start.
    expect(revealIn(now, { x: 500, y: 0, width: 26, height: 5000 }, ROOM).y).toBe(24);
  });
});

describe('the hand on the map', () => {
  let zoom: ZoomPan;
  function Canvas() {
    const frame = useRef<HTMLDivElement>(null);
    const world = useRef<HTMLDivElement>(null);
    zoom = useZoomPan(frame, world, 0);
    return (
      <div ref={frame} data-testid="frame">
        <div ref={world} className="kp-map__world">
          <button type="button">part</button>
        </div>
      </div>
    );
  }
  const pointer = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', button: 0, buttons: 1 });
  /** A click with the pointer; Enter on a button is one with `detail` 0. */
  const byHand = { detail: 1 };

  beforeEach(() => {
    stubMapLayout();
    // jsdom has neither.
    HTMLElement.prototype.setPointerCapture = () => undefined;
  });

  it('drags, and a drag picks nothing', () => {
    const picked: string[] = [];
    const { getByTestId, getByRole } = render(
      <div onClick={() => picked.push('click')}>
        <Canvas />
      </div>,
    );
    const frame = getByTestId('frame');
    const part = getByRole('button');
    const before = zoom.now();

    fireEvent.pointerDown(part, pointer(100, 100));
    fireEvent.pointerMove(frame, pointer(102, 101));
    expect(zoom.now()).toEqual(before);
    fireEvent.pointerMove(frame, pointer(160, 130));
    expect(zoom.now()).toEqual({ ...before, x: before.x + 60, y: before.y + 30 });
    expect(frame).toHaveAttribute('data-moving');
    fireEvent.pointerUp(frame, pointer(160, 130));
    fireEvent.click(part, byHand);
    expect(picked).toEqual([]);

    // A press without a move is a click.
    fireEvent.pointerDown(part, pointer(100, 100));
    fireEvent.pointerUp(frame, pointer(100, 100));
    fireEvent.click(part, byHand);
    expect(picked).toEqual(['click']);
  });

  it('lets go when the button was released outside the frame', () => {
    const { getByTestId, getByRole } = render(<Canvas />);
    const frame = getByTestId('frame');
    const before = zoom.now();
    fireEvent.pointerDown(getByRole('button'), pointer(100, 100));
    // Outside, the frame sees neither the way nor the release: the next move comes without a button.
    fireEvent.pointerMove(frame, { ...pointer(300, 200), buttons: 0 });
    fireEvent.pointerMove(frame, { ...pointer(360, 240), buttons: 0 });
    expect(zoom.now()).toEqual(before);
    expect(frame).not.toHaveAttribute('data-moving');
  });

  it('takes nothing from the keyboard after a drag that no click ended', () => {
    const picked: string[] = [];
    const { getByTestId, getByRole } = render(
      <div onClick={() => picked.push('click')}>
        <Canvas />
      </div>,
    );
    const frame = getByTestId('frame');
    fireEvent.pointerDown(getByRole('button'), pointer(100, 100));
    fireEvent.pointerMove(frame, pointer(160, 130));
    fireEvent.pointerUp(frame, pointer(160, 130));
    fireEvent.click(getByRole('button'), { detail: 0 });
    expect(picked).toEqual(['click']);
  });

  it('follows the wheel at once, and only a button glides', () => {
    const { played } = stubAnimations();
    const { getByTestId } = render(<Canvas />);
    const frame = getByTestId('frame');
    const { k } = zoom.now();
    fireEvent.wheel(frame, { deltaY: -100, clientX: 10, clientY: 10 });
    expect(zoom.now().k).toBeGreaterThan(k);
    expect(played).toHaveLength(0);
    zoom.zoomBy(ZOOM.step);
    expect(played).toHaveLength(1);
    expect(frame).not.toHaveAttribute('data-far');
    zoom.zoomBy(0.01);
    expect(frame).toHaveAttribute('data-far');
    expect(frame).toHaveAttribute('data-farther');
  });

  it('never loses the picture outside the frame', () => {
    render(<Canvas />);
    zoom.shift(-100_000, 100_000);
    const { x, y, k } = zoom.now();
    expect(x + 1000 * k).toBeGreaterThan(0);
    expect(y).toBeLessThan(700);
  });
});
