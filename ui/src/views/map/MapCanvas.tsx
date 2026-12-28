import { memo, useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type FocusEvent, type KeyboardEvent, type MouseEvent, type PointerEvent, type Ref, type RefObject } from 'react';

import { columnsFor, holdBox, type Box, type Columns, type MapIndex, type PartId, type Picture } from './mapModel';
import { MapLines } from './MapLines';
import { glideLive, glideView, offsetIn, placesOf, withData, type Places } from './mapMotion';
import { BoxView, Grows, GuardCard, NeedCard, SettingCard, WayCard } from './MapParts';
import type { Line } from './mapRelations';
import { MapTip } from './MapTip';
import { nextInDirection, type Direction } from './mapKeys';
import { needOf } from './needOf';
import { tipOf, type Tip } from './tipOf';
import { useZoomPan, ZOOM, type Rect } from './useZoomPan';

/** A pointer or a focus that has rested this long holds its box no more. */
const REST_MS = 10_000;
/** How long the pointer rests on a part before its tooltip shows; the next one then shows at once. */
const TIP_MS = 300;
const DIRECTION: Readonly<Record<string, Direction>> = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' };

export interface MapCanvasHandle {
  fit: () => void;
  zoomIn: () => void;
  zoomOut: () => void;
  /** Focus on the picked part, or on where the arrow keys were. */
  focus: () => void;
}

export interface MapCanvasProps {
  handle: Ref<MapCanvasHandle>;
  index: MapIndex;
  picture: Picture;
  /** Changes with the view, the filters and the size of the cluster: the parts then glide to a new arrangement and the map fits again. */
  viewKey: string;
  lines: readonly Line[];
  /** What stays lit, by `data-anchor` or `data-part`; null when nothing steps back. */
  lit: ReadonlySet<string> | null;
  picked: PartId | null;
  onPick: (part: PartId | null) => void;
  /** Width at the end that the details cover. */
  covered: number;
}

/** On a small cluster the squares themselves show what needs attention: no list for it. */
const needsIn = ({ level, lane }: Picture) => (level === 'pods' ? [] : lane.needs);

function Lane({ picture, index }: { picture: Picture; index: MapIndex }) {
  const { lane } = picture;
  const groups = [
    { title: 'Needs attention', cards: needsIn(picture).map((id) => ({ id, need: needOf(index, id) })).map(({ id, need }) => (need ? <NeedCard key={id} id={id} {...need} /> : null)) },
    { title: 'From outside', cards: lane.outside.map((way) => <WayCard key={way.key} way={way} />) },
    { title: 'Services', cards: lane.services.map((way) => <WayCard key={way.key} way={way} />) },
    { title: 'Guards', cards: lane.guards.map((guard) => <GuardCard key={guard.key} guard={guard} />) },
    { title: 'Settings that pick nodes', cards: lane.settings.map((s) => <SettingCard key={`${s.object}#${s.field ?? ''}`} setting={s} />) },
  ];
  return (
    <div className="kp-map__lane">
      {groups
        .filter((group) => group.cards.length > 0)
        .map((group) => (
          <div key={group.title} className="kp-map__group" role="group" aria-label={group.title}>
            <h2 className="kp-map__heading">
              <Grows>{group.title}</Grows>
            </h2>
            {group.cards}
          </div>
        ))}
    </div>
  );
}

/** The part an event is about, and the box it stands in. */
const partOf = (target: EventTarget | null) => (target instanceof Element ? target.closest<HTMLElement>('[data-part]') : null);
const boxOf = (target: EventTarget | null) => (target instanceof Element ? (target.closest<HTMLElement>('[data-box]')?.dataset.box ?? null) : null);
const isVisible = (element: HTMLElement) => element.offsetParent !== null;

interface Room {
  width: number;
  height: number;
}

/** The size of the frame, which decides how many boxes stand side by side. */
function useRoom(frameRef: RefObject<HTMLElement>): Room {
  const [room, setRoom] = useState<Room>({ width: 1200, height: 700 });
  useLayoutEffect(() => {
    const element = frameRef.current;
    if (!element) return undefined;
    const read = () => {
      // In steps, so that a scrollbar or a notice does not arrange the map anew.
      const width = Math.round(element.clientWidth / 64) * 64;
      const height = Math.round(element.clientHeight / 64) * 64;
      if (width > 0 && height > 0) setRoom((old) => (old.width === width && old.height === height ? old : { width, height }));
    };
    read();
    const observer = new ResizeObserver(read);
    observer.observe(element);
    return () => observer.disconnect();
  }, [frameRef]);
  return room;
}

/** The columns: chosen for a set of boxes and a size of the window, not for every pod that comes or goes. */
function useColumns(picture: Picture, viewKey: string, room: Room): Columns {
  const { lane, boxes } = picture;
  const cards = lane.outside.length + lane.services.length + lane.guards.length + lane.settings.length + needsIn(picture).length;
  const wanted = useMemo(() => columnsFor(boxes, cards, room, ZOOM), [boxes, cards, room]);
  const key = `${viewKey} ${boxes.length} ${room.width}x${room.height}`;
  const [chosen, setChosen] = useState({ key, columns: wanted });
  if (chosen.key !== key) setChosen({ key, columns: wanted });
  return chosen.key === key ? chosen.columns : wanted;
}

/**
 * The picture itself (docs/specs/ui-design.md, "Cluster map"): boxes and squares as HTML, the lines as
 * one layer behind the names. One tab stop; the arrow keys move between parts. The box under the
 * pointer, or with focus in it, stays where and as it is until the pointer leaves or has rested.
 */
export const MapCanvas = memo(function MapCanvas({ handle, index, picture, viewKey, lines, lit, picked, onPick, covered }: MapCanvasProps) {
  const frame = useRef<HTMLDivElement>(null);
  const world = useRef<HTMLDivElement>(null);
  const ghosts = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const helpId = useId();
  const zoom = useZoomPan(frame, world, covered);
  const room = useRoom(frame);
  const [tip, setTip] = useState<Tip | null>(null);
  const tipTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const showTip = (part: HTMLElement | null, wait: number) => {
    clearTimeout(tipTimer.current);
    if (!part) setTip(null);
    else tipTimer.current = setTimeout(() => frame.current && part.isConnected && setTip(tipOf(part, frame.current)), wait);
  };
  useEffect(() => () => clearTimeout(tipTimer.current), []);

  // ---------------------------------------------------------------- the box the reader is at

  /** The box under the pointer or with focus: it never moves on the screen. */
  const at = useRef<{ pointer: string | null; focus: string | null }>({ pointer: null, focus: null });
  /** The same while the reader is active in it: changes in it wait. */
  const [held, setHeld] = useState<string | null>(null);
  const rest = useRef<{ timer: ReturnType<typeof setTimeout> | undefined; since: number }>({ timer: undefined, since: 0 });
  const active = useCallback(() => {
    const now = Date.now();
    const box = at.current.pointer ?? at.current.focus;
    setHeld(box);
    if (now - rest.current.since < 1_000 && rest.current.timer !== undefined) return;
    clearTimeout(rest.current.timer);
    rest.current = { since: now, timer: setTimeout(() => setHeld(null), REST_MS) };
  }, []);
  useEffect(() => () => clearTimeout(rest.current.timer), []);

  const [shown, setShown] = useState({ picture, index, viewKey, held, source: picture });
  if (shown.source !== picture || shown.held !== held || shown.viewKey !== viewKey) {
    const same = shown.viewKey === viewKey;
    setShown({ picture: same ? holdBox(shown.picture, picture, held, index) : picture, index, viewKey, held, source: picture });
  }
  const now = shown.picture;
  const columns = useColumns(now, viewKey, room);

  // ---------------------------------------------------------------- from one arrangement to the next

  const places = useRef<{ all: Places; viewKey: string; room: Room } | null>(null);
  useLayoutEffect(() => {
    const root = world.current;
    const box = frame.current;
    if (!root || !box || !ghosts.current) return;
    const before = places.current;
    const from = zoom.now();
    const view = before?.viewKey !== viewKey;
    // Read, then write: the browser lays the page out once.
    const all = placesOf(root);
    if (view) zoom.fit(false);
    places.current = { all, viewKey, room };
    if (!before) return;
    if (view) {
      glideView(before.all, from, all, zoom.now(), { width: box.clientWidth, height: box.clientHeight }, root, svg.current);
      return;
    }
    // The window changed its size: a new arrangement, not something that happened in the cluster.
    if (before.room !== room) return;
    const mine = `box ${at.current.pointer ?? at.current.focus ?? ''}`;
    const old = before.all.get(mine);
    const place = all.get(mine);
    const by = old && place ? { x: old.x - place.x, y: old.y - place.y } : { x: 0, y: 0 };
    if (by.x !== 0 || by.y !== 0) zoom.shift(by.x * from.k, by.y * from.k);
    glideLive(before.all, all, ghosts.current, by);
  }, [now, viewKey, columns, room, zoom]);

  // A place that moved because a font came or the window changed is where the next change starts from.
  useEffect(() => {
    const root = world.current;
    if (!root) return undefined;
    const observer = new ResizeObserver(() => {
      if (places.current) places.current = { ...places.current, all: placesOf(root) };
    });
    observer.observe(root);
    return () => observer.disconnect();
  }, []);

  // ---------------------------------------------------------------- what is lit, and what is picked

  useLayoutEffect(() => {
    for (const element of world.current?.querySelectorAll<HTMLElement>('[data-part], [data-anchor]') ?? []) {
      const { part, anchor } = element.dataset;
      const on = lit?.has(anchor ?? part ?? '') ?? false;
      if (on !== (element.dataset.lit !== undefined)) {
        if (on) element.dataset.lit = '';
        else delete element.dataset.lit;
      }
      const isPicked = picked !== null && part === picked;
      if (isPicked !== (element.getAttribute('aria-pressed') === 'true')) {
        if (isPicked) element.setAttribute('aria-pressed', 'true');
        else element.removeAttribute('aria-pressed');
      }
    }
  }, [lit, picked, now, lines]);

  // ---------------------------------------------------------------- one tab stop

  const stop = useRef<HTMLElement | null>(null);
  const moveStop = useCallback((to: HTMLElement | null) => {
    if (stop.current === to) return;
    if (stop.current) stop.current.tabIndex = -1;
    if (to) to.tabIndex = 0;
    stop.current = to;
  }, []);
  const partFor = useCallback((id: PartId) => world.current?.querySelector<HTMLElement>(withData('part', id)) ?? null, []);
  const hadFocus = useRef(false);

  useLayoutEffect(() => {
    const root = world.current;
    if (!root) return;
    const lost = hadFocus.current && (document.activeElement === document.body || document.activeElement === null);
    if (!stop.current?.isConnected || !isVisible(stop.current)) {
      const box = at.current.focus ? root.querySelector<HTMLElement>(`${withData('box', at.current.focus)} [data-part]`) : null;
      moveStop(box ?? (picked ? partFor(picked) : null) ?? root.querySelector<HTMLElement>('[data-part]'));
    }
    // The part with focus has left the cluster: its box takes over, so the keyboard keeps its place.
    if (lost) stop.current?.focus({ preventScroll: true });
  }, [now, picked, partFor, moveStop]);

  const rectOf = useCallback((element: HTMLElement): Rect => ({ ...offsetIn(world.current ?? element, element), width: element.offsetWidth, height: element.offsetHeight }), []);

  // The picked part comes into view, also from an address, and never hides under the details.
  const shownPick = useRef<string | null>(null);
  useEffect(() => {
    const wanted = picked ? `${picked} ${viewKey} ${covered}` : null;
    if (shownPick.current === wanted) return;
    shownPick.current = wanted;
    if (!picked) return;
    const element = stop.current?.dataset.part === picked ? stop.current : partFor(picked);
    if (!element) return;
    moveStop(element);
    zoom.reveal(rectOf(element));
  }, [picked, viewKey, covered, zoom, partFor, moveStop, rectOf]);

  useImperativeHandle(
    handle,
    () => ({
      fit: () => zoom.fit(),
      zoomIn: () => zoom.zoomBy(ZOOM.step),
      zoomOut: () => zoom.zoomBy(1 / ZOOM.step),
      focus: () => stop.current?.focus({ preventScroll: true }),
    }),
    [zoom],
  );

  const goTo = (element: HTMLElement | null | undefined) => {
    if (!element) return;
    moveStop(element);
    element.focus({ preventScroll: true });
    zoom.reveal(rectOf(element));
  };

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    active();
    const from = partOf(event.target);
    const direction = DIRECTION[event.key];
    const zooms: Readonly<Record<string, () => void>> = {
      '+': () => zoom.zoomBy(ZOOM.step),
      '=': () => zoom.zoomBy(ZOOM.step),
      '-': () => zoom.zoomBy(1 / ZOOM.step),
      '0': () => zoom.fit(),
    };
    if (direction && from) {
      const all = [...(world.current?.querySelectorAll<HTMLElement>('[data-part]') ?? [])].filter(isVisible);
      const next = nextInDirection(rectOf(from), all.filter((e) => e !== from).map((element) => ({ element, rect: rectOf(element) })), direction);
      goTo(next?.element);
    } else if ((event.key === 'Home' || event.key === 'End') && from) {
      const all = [...(from.closest('[data-box], .kp-map__group')?.querySelectorAll<HTMLElement>('[data-part]') ?? [])].filter(isVisible);
      goTo(event.key === 'Home' ? all[0] : all.at(-1));
    } else if (zooms[event.key]) zooms[event.key]?.();
    else return;
    event.preventDefault();
  }

  function onClick(event: MouseEvent<HTMLDivElement>) {
    const part = partOf(event.target);
    if (part) moveStop(part);
    const id = (part?.dataset.part ?? null) as PartId | null;
    showTip(null, 0);
    if (id === null && picked === null) return;
    onPick(id === picked ? null : id);
  }

  function onPointerOver(event: PointerEvent<HTMLDivElement>) {
    if (event.pointerType === 'touch') return;
    at.current.pointer = boxOf(event.target);
    active();
    showTip(partOf(event.target), tip ? 0 : TIP_MS);
  }

  function onFocus(event: FocusEvent<HTMLDivElement>) {
    hadFocus.current = true;
    at.current.focus = boxOf(event.target);
    active();
    const part = partOf(event.target);
    if (part) moveStop(part);
    // Only for the keyboard: a click opens the details, which say more.
    if (part?.matches(':focus-visible')) showTip(part, 0);
  }

  function onBlur(event: FocusEvent<HTMLDivElement>) {
    if (event.currentTarget.contains(event.relatedTarget)) return;
    // No related target can also mean that the part itself has left the page (see above).
    hadFocus.current = event.relatedTarget === null && !event.target.isConnected;
    at.current.focus = null;
    active();
    showTip(null, 0);
  }

  return (
    <div
      ref={frame}
      className="kp-map__frame"
      role="group"
      aria-label="Cluster map"
      aria-describedby={helpId}
      data-dim={lit ? '' : undefined}
      onClick={onClick}
      onKeyDown={onKeyDown}
      onPointerOver={onPointerOver}
      onPointerMove={active}
      onWheel={() => showTip(null, 0)}
      onPointerLeave={() => {
        at.current.pointer = null;
        active();
        showTip(null, 0);
      }}
      onFocus={onFocus}
      onBlur={onBlur}
    >
      <p id={helpId} hidden>
        Arrow keys move between the parts, Enter opens one and Escape closes it. Plus and minus zoom, zero shows the whole map.
      </p>
      <div ref={world} className="kp-map__world" style={{ '--kp-map-columns': columns.boxes, '--kp-map-lanes': columns.lane } as CSSProperties}>
        <MapLines worldRef={world} picture={now} lines={lines} columns={columns} svgRef={svg} />
        <Lane picture={now} index={index} />
        <div className="kp-map__boxes">
          {now.boxes.map((box: Box) => (
            <BoxView key={box.id} box={box} />
          ))}
        </div>
        <div ref={ghosts} className="kp-map__ghosts" aria-hidden="true" />
      </div>
      <MapTip tip={tip} index={index} />
    </div>
  );
});
