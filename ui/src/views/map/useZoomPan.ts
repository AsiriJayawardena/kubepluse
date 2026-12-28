import { useCallback, useEffect, useMemo, useRef, type RefObject } from 'react';

import { DURATION, play } from '../../motion/play';

/** Where the picture stands in its frame: a point (x, y) of the picture shows at (x · k + this.x, …). */
export interface Transform {
  x: number;
  y: number;
  k: number;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** 30% to 240%. Below `far` the names of apps are too small to read, below `farther` those of nodes too. */
export const ZOOM = { min: 0.3, max: 2.4, far: 0.6, farther: 0.42, step: 1.3, fit: 1.2 } as const;

const MARGIN = 24;
/** Of the picture, at least this much stays in the frame, so it cannot be lost. */
const KEEP = 96;
/** A press that moves less than this is a click. */
const SLACK = 4;

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
export const css = (t: Transform) => `translate(${t.x}px, ${t.y}px) scale(${t.k})`;

/** Zooms by `factor` and keeps the point (px, py) of the frame where it is. */
export function zoomAt(t: Transform, factor: number, px: number, py: number): Transform {
  const k = clamp(t.k * factor, ZOOM.min, ZOOM.max);
  return { k, x: px - ((px - t.x) * k) / t.k, y: py - ((py - t.y) * k) / t.k };
}

/** All of the picture in the frame, or as much as 30% shows, from its start. */
export function fitTo(picture: { width: number; height: number }, room: { width: number; height: number }): Transform {
  const k = clamp(Math.min((room.width - 2 * MARGIN) / picture.width, (room.height - 2 * MARGIN) / picture.height), ZOOM.min, ZOOM.fit);
  return { k, x: Math.max(MARGIN, (room.width - picture.width * k) / 2), y: MARGIN };
}

/** The shortest way that brings `part` into the room. */
export function revealIn(t: Transform, part: Rect, room: { width: number; height: number }): Transform {
  const along = (start: number, size: number, end: number) => {
    const wanted = Math.min(size + 2 * MARGIN, end) - MARGIN;
    if (start < MARGIN) return MARGIN - start;
    return start + wanted > end ? end - start - wanted : 0;
  };
  return {
    k: t.k,
    x: t.x + along(part.x * t.k + t.x, part.width * t.k, room.width),
    y: t.y + along(part.y * t.k + t.y, part.height * t.k, room.height),
  };
}

export interface ZoomPan {
  now: () => Transform;
  /** Shows all of it. Glides unless told not to. */
  fit: (glide?: boolean) => void;
  zoomBy: (factor: number) => void;
  /** Moves the picture, if needed, so that the part is in view and not under the details. */
  reveal: (part: Rect) => void;
  /** Moves the picture at once, to keep something in it where it is on the screen. */
  shift: (dx: number, dy: number) => void;
}

/**
 * Zoom and move of the map (docs/specs/ui-design.md, "Cluster map"): the wheel and a pinch zoom at
 * the pointer, dragging moves, and only `transform` changes, written straight to the element, so
 * nothing is rendered again for it. `covered` is the width at the end that the details hide.
 */
export function useZoomPan(frameRef: RefObject<HTMLElement>, worldRef: RefObject<HTMLElement>, covered: number): ZoomPan {
  const current = useRef<Transform>({ x: MARGIN, y: MARGIN, k: 1 });
  /** Whether the picture still stands as Fit left it; it then follows the size of the window. */
  const fitted = useRef(true);
  const hidden = useRef(covered);
  useEffect(() => {
    hidden.current = covered;
  }, [covered]);

  const write = useCallback(
    (next: Transform) => {
      const element = worldRef.current;
      const box = frameRef.current;
      if (!element || !box) return;
      const width = element.offsetWidth * next.k;
      const height = element.offsetHeight * next.k;
      current.current = {
        k: next.k,
        x: clamp(next.x, KEEP - width, Math.max(KEEP - width, box.clientWidth - KEEP)),
        y: clamp(next.y, KEEP - height, Math.max(KEEP - height, box.clientHeight - KEEP)),
      };
      element.style.transform = css(current.current);
      // Two marks, set only when they change: each restyles the names of the whole map.
      box.toggleAttribute('data-far', next.k < ZOOM.far);
      box.toggleAttribute('data-farther', next.k < ZOOM.farther);
    },
    [frameRef, worldRef],
  );

  const glideTo = useCallback(
    (next: Transform) => {
      const from = css(current.current);
      write(next);
      const to = css(current.current);
      if (worldRef.current && from !== to) play(worldRef.current, [{ transform: from }, { transform: to }], { duration: DURATION.panel });
    },
    [worldRef, write],
  );

  /** A hand on the map takes over from a glide, from where the picture is at that moment. */
  const grab = useCallback(() => {
    const element = worldRef.current;
    fitted.current = false;
    if (!element || typeof element.getAnimations !== 'function') return;
    const running = element.getAnimations();
    if (running.length === 0) return;
    const seen = new DOMMatrixReadOnly(getComputedStyle(element).transform);
    for (const animation of running) animation.cancel();
    write({ k: seen.a, x: seen.e, y: seen.f });
  }, [worldRef, write]);

  const fit = useCallback(
    (glide = true) => {
      const element = worldRef.current;
      const box = frameRef.current;
      if (!element || !box || element.offsetWidth === 0 || box.clientWidth === 0) return;
      const next = fitTo({ width: element.offsetWidth, height: element.offsetHeight }, { width: box.clientWidth, height: box.clientHeight });
      if (glide) glideTo(next);
      else write(next);
      fitted.current = true;
    },
    [frameRef, worldRef, glideTo, write],
  );

  useEffect(() => {
    const box = frameRef.current;
    const element = worldRef.current;
    if (!box || !element) return undefined;
    const pointers = new Map<number, { x: number; y: number }>();
    let start: { x: number; y: number } | null = null;
    let dragged = false;
    let settle: ReturnType<typeof setTimeout> | undefined;

    // While it moves, the browser moves a finished picture; once still, it draws the text sharp again.
    const moving = (on: boolean) => {
      clearTimeout(settle);
      if (on) box.dataset.moving = '';
      else settle = setTimeout(() => delete box.dataset.moving, 160);
    };
    const place = (event: { clientX: number; clientY: number }) => {
      const at = box.getBoundingClientRect();
      return { x: event.clientX - at.left, y: event.clientY - at.top };
    };

    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      grab();
      const lines = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16 : 1;
      const at = place(event);
      // A pinch on a touchpad comes as a wheel with Ctrl, in much smaller steps.
      write(zoomAt(current.current, Math.exp(-event.deltaY * lines * (event.ctrlKey ? 0.01 : 0.0016)), at.x, at.y));
      moving(true);
      moving(false);
    };
    const onDown = (event: PointerEvent) => {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      dragged = false;
      pointers.set(event.pointerId, place(event));
      start = place(event);
    };
    const onMove = (event: PointerEvent) => {
      const before = pointers.get(event.pointerId);
      if (!before || !start) return;
      // The button was let go outside the frame, before the frame had the pointer: no `pointerup` came here.
      if (event.buttons === 0) {
        onUp(event);
        return;
      }
      const at = place(event);
      if (!dragged) {
        if (Math.hypot(at.x - start.x, at.y - start.y) < SLACK) return;
        dragged = true;
        grab();
        moving(true);
        for (const id of pointers.keys()) box.setPointerCapture(id);
      }
      const other = [...pointers].find(([id]) => id !== event.pointerId)?.[1];
      pointers.set(event.pointerId, at);
      const { x, y, k } = current.current;
      if (other) {
        const factor = Math.hypot(at.x - other.x, at.y - other.y) / Math.max(1, Math.hypot(before.x - other.x, before.y - other.y));
        const middle = { x: (at.x + other.x) / 2, y: (at.y + other.y) / 2 };
        write(zoomAt({ k, x: x + (at.x - before.x) / 2, y: y + (at.y - before.y) / 2 }, factor, middle.x, middle.y));
      } else {
        write({ k, x: x + at.x - before.x, y: y + at.y - before.y });
      }
    };
    const onUp = (event: PointerEvent) => {
      if (!pointers.delete(event.pointerId) || pointers.size > 0) return;
      start = null;
      if (dragged) moving(false);
    };
    // The click that ends a drag picks nothing. Enter on a part is a click too, without a pointer (`detail` 0).
    const onClick = (event: MouseEvent) => {
      if (!dragged || event.detail === 0) return;
      dragged = false;
      event.stopPropagation();
      event.preventDefault();
    };

    box.addEventListener('wheel', onWheel, { passive: false });
    box.addEventListener('pointerdown', onDown);
    box.addEventListener('pointermove', onMove);
    box.addEventListener('pointerup', onUp);
    box.addEventListener('pointercancel', onUp);
    box.addEventListener('click', onClick, { capture: true });
    const observer = new ResizeObserver(() => {
      if (fitted.current) fit(false);
      else write(current.current);
    });
    observer.observe(box);
    return () => {
      clearTimeout(settle);
      box.removeEventListener('wheel', onWheel);
      box.removeEventListener('pointerdown', onDown);
      box.removeEventListener('pointermove', onMove);
      box.removeEventListener('pointerup', onUp);
      box.removeEventListener('pointercancel', onUp);
      box.removeEventListener('click', onClick, { capture: true });
      observer.disconnect();
    };
  }, [frameRef, worldRef, fit, grab, write]);

  return useMemo(
    () => ({
      now: () => current.current,
      fit,
      zoomBy: (factor) => {
        const box = frameRef.current;
        if (!box) return;
        grab();
        glideTo(zoomAt(current.current, factor, (box.clientWidth - hidden.current) / 2, box.clientHeight / 2));
      },
      reveal: (part) => {
        const box = frameRef.current;
        if (!box || box.clientWidth === 0) return;
        const next = revealIn(current.current, part, { width: box.clientWidth - hidden.current, height: box.clientHeight });
        if (next.x === current.current.x && next.y === current.current.y) return;
        grab();
        glideTo(next);
      },
      shift: (dx, dy) => {
        const { x, y, k } = current.current;
        write({ k, x: x + dx, y: y + dy });
      },
    }),
    [frameRef, fit, glideTo, grab, write],
  );
}
