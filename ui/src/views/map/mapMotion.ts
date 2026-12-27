/**
 * How the map moves from one arrangement to the next (docs/specs/ui-design.md, "Motion"). Layout has
 * put everything in its new place already; what moved glides there from where it was, with
 * `transform` only. Nothing here runs when the reader asked for less motion (motion/play.ts).
 */
import { DURATION, play } from '../../motion/play';
import type { Transform } from './useZoomPan';

/** Where a part stands on the map, in px at 100%. */
export interface Place {
  x: number;
  y: number;
  /** What it stands in, and moves with: a square in its block, a block in its box. */
  inside: string | null;
  element: HTMLElement;
}
export type Places = ReadonlyMap<string, Place>;

/** More squares than this in view do not glide: the new arrangement fades in as one. */
const MOST_IN_FLIGHT = 300;
const PARTS = '[data-box], [data-block], [data-square], [data-card]';

/** The selector for an element whose `data-…` attribute has this value; keys hold dots and slashes. */
export function withData(name: string, value: string): string {
  return `[data-${name}="${value.replace(/["\\]/g, '\\$&')}"]`;
}

/** The place layout gives an element, whatever it is gliding through at the moment. */
export function offsetIn(world: HTMLElement, element: HTMLElement): { x: number; y: number } {
  let x = 0;
  let y = 0;
  for (let at: HTMLElement | null = element; at && at !== world; at = at.offsetParent as HTMLElement | null) {
    x += at.offsetLeft;
    y += at.offsetTop;
  }
  return { x, y };
}

function keyOf(element: HTMLElement): string {
  const { box, block, square, card } = element.dataset;
  if (box !== undefined) return `box ${box}`;
  if (block !== undefined) return `block ${block}`;
  return square !== undefined ? `square ${square}` : `card ${card}`;
}

export function placesOf(world: HTMLElement): Places {
  const places = new Map<string, Place>();
  for (const element of world.querySelectorAll<HTMLElement>(PARTS)) {
    const parent = element.parentElement?.closest<HTMLElement>('[data-box], [data-block]');
    places.set(keyOf(element), { ...offsetIn(world, element), inside: parent && world.contains(parent) ? keyOf(parent) : null, element });
  }
  return places;
}

const fadeIn = (element: Element, duration: number = DURATION.panel) => play(element, [{ opacity: 0, offset: 0 }], { duration });

/** A pod that left fades out where it was, as a picture that no hand or reader can reach. */
function fadeOut(ghosts: HTMLElement, place: Place, by: { x: number; y: number }): void {
  const ghost = document.createElement('span');
  ghost.className = place.element.className;
  ghost.style.position = 'absolute';
  ghost.style.left = `${place.x - by.x}px`;
  ghost.style.top = `${place.y - by.y}px`;
  ghost.append(...[...place.element.childNodes].map((node) => node.cloneNode(true)));
  ghosts.append(ghost);
  const fade = play(ghost, [{ opacity: 0 }], { duration: DURATION.panel });
  if (fade) void fade.finished.catch(() => undefined).then(() => ghost.remove());
  else ghost.remove();
}

/**
 * A live change: neighbours glide to their new place, a new part fades in and one that left fades out.
 * `by` is how far the map itself moved to keep the box under the pointer where it is.
 */
export function glideLive(before: Places, now: Places, ghosts: HTMLElement, by: { x: number; y: number }): void {
  const moves: [HTMLElement, number, number][] = [];
  const news: HTMLElement[] = [];
  for (const [key, place] of now) {
    const old = before.get(key);
    if (!old || old.inside !== place.inside) {
      // What stands in a new box or block comes with it.
      if (place.inside === null || before.has(place.inside)) news.push(place.element);
      continue;
    }
    const inNow = place.inside === null ? { x: by.x, y: by.y } : { x: -(now.get(place.inside)?.x ?? 0), y: -(now.get(place.inside)?.y ?? 0) };
    const inOld = place.inside === null ? { x: 0, y: 0 } : { x: -(before.get(place.inside)?.x ?? 0), y: -(before.get(place.inside)?.y ?? 0) };
    const dx = old.x + inOld.x - place.x - inNow.x;
    const dy = old.y + inOld.y - place.y - inNow.y;
    if (dx !== 0 || dy !== 0) moves.push([place.element, dx, dy]);
  }
  const left = [...before].filter(([key]) => key.startsWith('square ') && !now.has(key)).map(([, place]) => place);
  if (moves.length + news.length + left.length > MOST_IN_FLIGHT) return;
  for (const [element, dx, dy] of moves) {
    play(element, [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'translate(0, 0)' }], { duration: DURATION.panel, composite: 'add' });
  }
  for (const element of news) fadeIn(element);
  for (const place of left) fadeOut(ghosts, place, by);
}

/**
 * Another view or filter: each square glides from where it was on the screen to its new place, then the
 * lines fade in. The zoom may differ between the two, so the squares change size on the way.
 */
export function glideView(before: Places, from: Transform, now: Places, to: Transform, room: { width: number; height: number }, world: HTMLElement, lines: Element | null): void {
  const flights: [HTMLElement, Keyframe[]][] = [];
  const news: HTMLElement[] = [];
  const inView = (x: number, y: number) => x > -40 && y > -40 && x < room.width && y < room.height;
  for (const [key, place] of now) {
    if (!key.startsWith('square ')) continue;
    const old = before.get(key);
    const end = { x: place.x * to.k + to.x, y: place.y * to.k + to.y };
    if (!old) {
      if (inView(end.x, end.y)) news.push(place.element);
      continue;
    }
    const start = { x: old.x * from.k + from.x, y: old.y * from.k + from.y };
    if (!inView(start.x, start.y) && !inView(end.x, end.y)) continue;
    const first = `translate(${(start.x - end.x) / to.k}px, ${(start.y - end.y) / to.k}px) scale(${from.k / to.k})`;
    flights.push([place.element, [{ transform: first }, { transform: 'translate(0px, 0px) scale(1)' }]]);
  }
  if (flights.length === 0 || flights.length + news.length > MOST_IN_FLIGHT) {
    fadeIn(world);
    return;
  }
  for (const [element, keyframes] of flights) play(element, keyframes, { duration: DURATION.view });
  for (const element of news) fadeIn(element, DURATION.view);
  if (lines) play(lines, [{ opacity: 0, offset: 0 }, { opacity: 0, offset: DURATION.view / (DURATION.view + DURATION.page) }], { duration: DURATION.view + DURATION.page });
}
