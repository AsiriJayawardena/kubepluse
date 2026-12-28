import { Button, Link } from '@carbon/react';
import { useCallback, useDeferredValue, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { Link as RouterLink, useLocation, useNavigate } from 'react-router';

import { useClusterMap, useMapNodes, useMapPods } from '../../api/hooks/map';
import type { ClusterMap } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { EmptyState } from '../../components/data/states';
import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { behindWords } from '../../lib/behind';
import { useBreakpoint } from '../../lib/breakpoints';
import { count, formatTimestamp } from '../../lib/format';
import { incidentHref } from '../../lib/links';
import { usePresence } from '../../motion/usePresence';
import { INCIDENT_TYPE_LABEL, isIncidentType } from '../incidents/incidentModel';
import { arrange, choicesSearch, filtersSet, findPart, groupKey, indexMap, isComplete, leftOut, namespacesOf, owningApp, partKey, partKind, podId, readChoices, settingId, shortLane, statusWords, unreadWords, type Block, type MapChoices, type PartId, type Picture } from './mapModel';
import { MapCanvas, type MapCanvasHandle } from './MapCanvas';
import { MapDetails, type Extra } from './MapDetails';
import { MapList } from './MapList';
import { LookSign } from './MapParts';
import { connectedParts, findParts, linesOf, litAnchors, type Line } from './mapRelations';
import { MapToolbar } from './MapToolbar';
import { keyOfSigns } from './mapWords';
import { PodsRead } from './partContext';
import './map.scss';

const PANEL_WIDTH = 340;

/** The map's own status: what stands out, and when core answered last, or since when it has nothing new to say. */
function StatusLine({ sentences, answeredAt, outOfDate, found }: { sentences: readonly string[]; answeredAt: number; outOfDate: string | null; found: number | null }) {
  const at = outOfDate ?? new Date(answeredAt).toISOString();
  const time = formatTimestamp(at);
  return (
    <>
      <span role="status">{found === null ? sentences.join(' ') : found === 0 ? 'Nothing on the map has that name.' : `${count(found, 'part')} found. Enter opens the first.`}</span>{' '}
      {time ? (
        <time className="kp-map__time" dateTime={at} title={time}>
          {`${outOfDate ? 'As of' : 'Updated'} ${time.slice(11)}`}
        </time>
      ) : null}
    </>
  );
}

/** Names each sign in use, what core left out, and what the map never draws. */
function MapKey({ map, picture, lines, moreNodes }: { map: ClusterMap; picture: Picture; lines: readonly Line[]; moreNodes: number }) {
  const signs = useMemo(
    () => keyOfSigns(picture.boxes.flatMap((b) => [...b.blocks, ...b.system].flatMap((block) => block.pods)), picture.boxes.flatMap((b) => b.nodes), picture.boxes.flatMap((b) => b.apps)),
    [picture],
  );
  const lost = lines.some((line) => line.lost);
  return (
    <div className="kp-map__key" role="group" aria-label="Key">
      {signs.length > 0 || lost ? (
        <ul>
          {signs.map(({ look, words }) => (
            <li key={look}>
              <span className={`kp-map__square kp-map__square--${look} kp-map__square--sample`} aria-hidden="true">
                <LookSign look={look} />
              </span>
              {words}
            </li>
          ))}
          {lost ? (
            <li>
              <svg className="kp-map__sample-line" viewBox="0 0 34 12" aria-hidden="true">
                <path d="M0 6h22" />
                <path className="kp-map__sample-end" d="M24 2l8 8m0 -8l-8 8" />
              </svg>
              A setting would lose this node
            </li>
          ) : null}
        </ul>
      ) : null}
      {leftOut(map, picture, moreNodes).map(({ text, to }) => (to ? (
        <Link key={text} as={RouterLink} to={to}>
          {text}
        </Link>
      ) : (
        <span key={text}>{text}</span>
      )))}
      <span className="kp-map__second">Not drawn: Secrets, volumes, network policies, traffic</span>
    </div>
  );
}

/** No box is left. That nothing needs attention is said only where it is so. */
function NothingDrawn({ map, picture, choices, small, onClear }: { map: ClusterMap; picture: Picture; choices: MapChoices; small: boolean; onClear: () => void }) {
  const { outside, services, guards, settings } = picture.lane;
  const cards = outside.length + services.length + guards.length + settings.length > 0;
  const filtered = filtersSet(choices) > 0;
  let title = 'Nothing to draw';
  let body = filtered ? 'The filters leave no part.' : null;
  if (!isComplete(map)) {
    body = 'KubePulse does not know all of the cluster at the moment, so parts may be missing.';
  } else if (choices.problems) {
    title = !cards ? 'Nothing here needs attention' : choices.by === 'node' ? 'No node or pod needs attention' : 'No app needs attention';
    if (cards) body = `What does is listed ${small ? 'here too' : 'on the left'}.`;
  }
  return (
    <div className="kp-map__empty">
      <EmptyState title={title}>{body}</EmptyState>
      {filtered ? (
        <Button kind="ghost" size="sm" onClick={onClear}>
          Clear the filters
        </Button>
      ) : null}
    </div>
  );
}

function Skeleton() {
  return (
    <div className="kp-map__skeleton kp-comes-late" role="status" aria-busy="true" aria-label="Loading the map">
      {[0, 1, 2, 3].map((i) => (
        <span key={i} className="kp-map__skeleton-box" />
      ))}
    </div>
  );
}

/** What a large cluster's map is asked for on top: the open group's nodes, and the pods of the picked node or app. */
function useExtra(map: ClusterMap | undefined, pick: PartId | null) {
  const large = map !== undefined && map.level !== 'pods';
  const kind = pick ? partKind(pick) : null;
  const key = pick ? partKey(pick) : '';
  const [asked, setAsked] = useState<{ pick: PartId | null; group: string | null; pods: { node: string } | { app: string } | null }>({ pick: null, group: null, pods: null });
  if (asked.pick !== pick) {
    setAsked({
      pick,
      // A group stays open while its nodes are looked at, and pods stay while one of them is.
      group: kind === 'group' ? key : asked.group,
      pods: kind === 'node' ? { node: key } : kind === 'app' ? { app: key } : kind === 'pod' ? asked.pods : null,
    });
  }
  const wanted = map?.level === 'groups' ? asked.group : null;
  const nodes = useMapNodes(wanted);
  const pods = useMapPods(large ? asked.pods : null);
  // A group opens once its nodes are there; until then the one before it stays open.
  const [first] = nodes.data?.items ?? [];
  const group = wanted === null || nodes.data === undefined ? null : nodes.isPlaceholderData && first ? groupKey(first) : wanted;
  const missing = (what: 'pods' | 'nodes', { isError, data, refetch, isFetching }: typeof nodes | typeof pods): Extra['failed'] =>
    isError && data === undefined ? { what, retry: () => void refetch(), trying: isFetching } : null;
  const extra: Extra = {
    pods: large && (kind === 'node' || kind === 'app') ? (pods.data?.items ?? null) : undefined,
    more: Boolean(pods.data?.next_cursor),
    failed: kind === 'group' ? missing('nodes', nodes) : missing('pods', pods),
  };
  return { group, nodes: nodes.data?.items, pods: pods.data?.items, cut: Boolean(nodes.data?.next_cursor), extra };
}

/**
 * Route `/map` (docs/specs/ui-design.md, "Cluster map"): where things run, what reaches them, and what
 * can hold up an upgrade. The address holds the view; core decides what counts as a problem, and
 * nothing here changes the cluster.
 */
export function MapView() {
  const { search } = useLocation();
  const navigate = useNavigate();
  const breakpoint = useBreakpoint();
  const choices = useMemo(() => readChoices(new URLSearchParams(search)), [search]);
  const change = useCallback((next: Partial<MapChoices>) => void navigate({ search: choicesSearch({ ...choices, ...next }) }, { replace: true }), [navigate, choices]);

  const query = useClusterMap();
  const map = query.data;
  const named = useMemo(() => (map && choices.pick ? owningApp(map, choices.pick) : choices.pick), [map, choices.pick]);
  const { nodes, pods, group, cut, extra } = useExtra(map, named);
  const index = useMemo(() => (map ? indexMap(map, { nodes: nodes ?? [], pods: pods ?? [] }) : null), [map, nodes, pods]);
  const moreNodes = useMemo(() => {
    if (!index || group === null || !cut) return 0;
    return (index.groups.get(group)?.nodes ?? 0) - [...index.nodes.values()].filter((n) => groupKey(n) === group).length;
  }, [index, group, cut]);
  const { by, namespace, system, problems, connections } = choices;
  const whole = useMemo(() => (index ? arrange(index, { by, namespace, system, problems, connections, pick: null }, group) : null), [index, by, namespace, system, problems, connections, group]);

  const [text, setText] = useState('');
  const wanted = useDeferredValue(text);
  const found = useMemo(() => (index && wanted.trim() !== '' ? findParts(index, wanted) : null), [index, wanted]);

  const pick = index && named ? (findPart(index, named) ?? named) : named;
  const known = index !== null && pick !== null && findPart(index, pick) !== null;
  // What was found, or the picked part with what it is connected to: it shows, and the rest steps back.
  const keep = useMemo<ReadonlySet<PartId> | null>(() => {
    if (found && found.length > 0) return new Set(found);
    return index && pick && known ? connectedParts(index, pick) : null;
  }, [index, found, pick, known]);
  const small = breakpoint === 'sm';
  const picture = useMemo(() => whole && shortLane(whole, keep), [whole, keep]);
  const lit = useMemo(() => (picture && keep ? litAnchors(picture, keep) : null), [picture, keep]);
  const lines = useMemo(() => (index && picture ? linesOf(index, picture, { connections }, lit) : []), [index, picture, connections, lit]);

  const canvas = useRef<MapCanvasHandle>(null);
  const onPick = useCallback(
    (part: PartId | null) => {
      if (part) setText('');
      change({ pick: part });
    },
    [change],
  );
  // Closing the details gives the focus back to the part they were about, or to the row of the list.
  const row = useRef<HTMLElement | null>(null);
  const close = useCallback(
    (part: PartId | null) => {
      onPick(part);
      if (part !== null) return;
      if (canvas.current) canvas.current.focus();
      else row.current?.focus();
    },
    [onPick],
  );

  // The panel keeps its last part while it slides away.
  const panel = useRef<HTMLDivElement>(null);
  const { present, leaving } = usePresence(pick !== null && index !== null, panel);
  const [last, setLast] = useState(pick);
  if (pick !== null && last !== pick) setLast(pick);
  const open = pick ?? last;

  // Not every part has a place in every view: a CronJob between two runs stands on no node.
  const hiddenByFilters = useMemo(() => {
    if (!index || !whole || !pick || !known || (namespace === '' && system && !problems) || shows(whole, pick)) return false;
    return shows(arrange(index, { by, namespace: '', system: true, problems: false, connections: false, pick: null }, group), pick);
  }, [index, whole, pick, known, by, namespace, system, problems, group]);
  const unread = map ? unreadWords(map.unread) : null;
  const clearFilters = () => change({ namespace: '', system: true, problems: false });

  // Escape ends the pick wherever the focus is on the page. It is caught on its way down, because Carbon's
  // search field keeps it for itself; a field that holds text empties itself first.
  const stage = useRef<HTMLDivElement>(null);
  const onEscape = (event: KeyboardEvent<HTMLDivElement>) => {
    const { target } = event;
    if (event.key !== 'Escape' || !pick || (target instanceof HTMLInputElement && target.matches('[type="search"], [type="text"]') && target.value !== '')) return;
    if (target instanceof Node && stage.current?.contains(target)) close(null);
    else onPick(null);
  };

  return (
    <div className={`kp-map${small ? ' kp-map--list' : ''}`} onKeyDownCapture={onEscape}>
      <PageHeader
        title="Cluster map"
        description={
          map && picture ? (
            <StatusLine sentences={statusWords(map, picture.hidden)} answeredAt={query.dataUpdatedAt} outOfDate={map.behind?.all ? map.behind.since : null} found={found?.length ?? null} />
          ) : (
            'Where things run, what reaches them, and what can hold up an upgrade.'
          )
        }
      />
      <MapToolbar
        choices={choices}
        namespaces={index ? namespacesOf(index) : []}
        onChange={change}
        text={text}
        onText={setText}
        onFind={() => {
          const first = index ? findParts(index, text)[0] : undefined;
          if (first) onPick(first);
        }}
        canvas={small ? null : canvas}
      />
      <div ref={stage} className="kp-map__stage">
        <div className="kp-map__notices">
          <DataNotices query={query} what="the map" />
          {/* It covers a corner of the map, so it can go: the status line keeps saying it. */}
          {map?.behind ? <Notice key={map.behind.since} kind="warning" {...behindWords(map.behind)} dismissible /> : null}
          {map && !map.synced ? <Notice kind="info" title="KubePulse is still reading the cluster" body="Parts appear on the map as they come in." /> : null}
          {unread ? <Notice kind="warning" title="Some parts may be missing" body={unread} dismissible /> : null}
          {map?.incidents.map((incident) => (
            <Notice
              key={incident.id}
              kind="warning"
              title={`Open incident about the whole cluster: ${isIncidentType(incident.type) ? INCIDENT_TYPE_LABEL[incident.type] : incident.type}`}
              action={{ label: 'View incident', onClick: () => void navigate(incidentHref(incident.id)) }}
            />
          ))}
        </div>
        {query.isPending ? <Skeleton /> : null}
        {map && index && picture ? (
          <PodsRead.Provider value={index.podsRead}>
            {small ? (
              <MapList
                picture={picture}
                index={index}
                onPick={(part, from) => {
                  row.current = from;
                  onPick(part);
                }}
              />
            ) : (
              <MapCanvas
                handle={canvas}
                index={index}
                picture={picture}
                viewKey={[by, namespace, system, problems, picture.level, group ?? ''].join(' ')}
                lines={lines}
                lit={lit}
                picked={pick}
                onPick={onPick}
                covered={pick ? PANEL_WIDTH : 0}
              />
            )}
            {picture.boxes.length === 0 ? <NothingDrawn map={map} picture={picture} choices={choices} small={small} onClear={clearFilters} /> : null}
          </PodsRead.Provider>
        ) : null}
        {present && open && index ? (
          <div ref={panel} className="kp-map__details" data-kp-leaving={leaving || undefined}>
            <MapDetails index={index} pick={open} extra={extra} takesFocus={small} onPick={close} onShow={hiddenByFilters ? clearFilters : null} />
          </div>
        ) : null}
      </div>
      {map && picture ? <MapKey map={map} picture={picture} lines={lines} moreNodes={moreNodes} /> : null}
    </div>
  );
}

function shows(picture: Picture, pick: PartId): boolean {
  const { lane, boxes } = picture;
  const key = partKey(pick);
  const inBlocks = (test: (block: Block) => boolean) => boxes.some((box) => box.blocks.some(test) || box.system.some(test));
  switch (partKind(pick)) {
    case 'pod':
      return inBlocks((block) => block.pods.some((pod) => podId(pod) === pick));
    case 'app':
      return inBlocks((block) => block.key === key) || boxes.some((box) => box.apps.some((app) => app.key === key));
    case 'node':
      return boxes.some((box) => box.node?.name === key || box.nodes.some((node) => node.name === key));
    case 'group':
      return boxes.some((box) => box.group?.key === key);
    case 'way':
      return [...lane.outside, ...lane.services].some((way) => way.key === key);
    case 'guard':
      return lane.guards.some((guard) => guard.key === key);
    case 'setting':
      return lane.settings.some((setting) => settingId(setting) === pick);
  }
}
