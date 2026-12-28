import { Button, Link, SkeletonText } from '@carbon/react';
import { Application, Close, Earth, KubernetesPod, KubernetesWorkerNode, Network_4, Security, SettingsAdjust, type CarbonIconType } from '@carbon/icons-react';
import { useEffect, useId, useRef, useState, type MouseEvent } from 'react';
import { Link as RouterLink } from 'react-router';

import { useFinding } from '../../api/hooks';
import { useIncident } from '../../api/hooks/incidents';
import type { MapFinding, MapIncident, MapPod } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { ClampedText, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { count } from '../../lib/format';
import { findingHref, incidentHref } from '../../lib/links';
import { parseObjectKey } from '../../lib/objects';
import { useNow } from '../../lib/useNow';
import { INCIDENT_TYPE_LABEL, isIncidentType } from '../incidents/incidentModel';
import { partKey, partKind, podId, type MapIndex, type PartId, type PartKind } from './mapModel';
import { PodSquare } from './MapParts';
import { detailsOf, type Connection, type Details, type Stored } from './mapRelations';
import { appName, causeWords, withoutSecretNames } from './mapWords';
import { PartTabIndex } from './partContext';

const ICONS: Readonly<Record<PartKind, CarbonIconType>> = {
  pod: KubernetesPod,
  app: Application,
  node: KubernetesWorkerNode,
  group: KubernetesWorkerNode,
  way: Network_4,
  guard: Security,
  setting: SettingsAdjust,
};

/** Entries of "Connected to" before "Show all". */
const FIRST = 8;

const typeWords = (type: string) => (isIncidentType(type) ? INCIDENT_TYPE_LABEL[type] : type);

/** What core stored about it, without the names of Secrets: the incident's likely cause, or the finding's message, and where to read on. */
function StoredText({ severity, title, about, text, waiting, to, open }: { severity: MapFinding['severity']; title: string; about: string | null; text: string | null; waiting: boolean; to: string; open: string }) {
  return (
    <div className="kp-map__stored">
      <SeverityLabel severity={severity}>{title}</SeverityLabel>
      {about ? <span className="kp-map__second">{`About ${about}`}</span> : null}
      {text ? <ClampedText text={text} lines={3} /> : waiting ? <SkeletonText className="kp-map__waiting" /> : null}
      <Link as={RouterLink} to={to}>
        {open}
      </Link>
    </div>
  );
}

function StoredIncident({ incident }: { incident: Stored<MapIncident> }) {
  const { data, isPending } = useIncident(incident.id);
  const cause = data?.likely_cause ? causeWords(data.type, data.likely_cause) : null;
  return <StoredText severity={incident.severity} title={typeWords(incident.type)} about={incident.about} text={cause} waiting={isPending} to={incidentHref(incident.id)} open="Open the incident" />;
}

function StoredFinding({ finding }: { finding: Stored<MapFinding> }) {
  const { data, isPending } = useFinding(finding.id);
  return (
    <StoredText severity={finding.severity} title="Open finding" about={finding.about} text={data?.message ? withoutSecretNames(data.message) : null} waiting={isPending} to={findingHref(finding.id)} open="Open the finding" />
  );
}

function MoreStored({ details }: { details: Details }) {
  const incidents = details.incidents.slice(1);
  const findings = details.findings.slice(1);
  if (incidents.length + findings.length === 0) return null;
  return (
    <ul className="kp-map__more-stored">
      {incidents.map((i) => (
        <li key={i.id}>
          <Link as={RouterLink} to={incidentHref(i.id)}>
            {typeWords(i.type)}
          </Link>
          {i.about ? ` on ${i.about}` : null}
        </li>
      ))}
      {findings.map((f) => (
        <li key={f.id}>
          <Link as={RouterLink} to={findingHref(f.id)}>
            {f.kb_id}
          </Link>
        </li>
      ))}
      {details.more.incidents > 0 ? <li>{`${count(details.more.incidents, 'more open incident')}`}</li> : null}
      {details.more.findings > 0 ? <li>{`${count(details.more.findings, 'more open finding')}`}</li> : null}
    </ul>
  );
}

function Connections({ connections, onPick }: { connections: readonly Connection[]; onPick: (id: PartId) => void }) {
  const [all, setAll] = useState(false);
  if (connections.length === 0) return null;
  const shown = all ? connections : connections.slice(0, FIRST);
  return (
    <section>
      <h3 className="kp-map__heading">Connected to</h3>
      <ul className="kp-map__connections">
        {shown.map((c, i) => {
          const Icon = c.what.startsWith('Ingress') ? Earth : ICONS[partKind(c.id)];
          return (
            <li key={`${c.id}${i}`}>
              <button type="button" className="kp-map__connection" onClick={() => onPick(c.id)}>
                <Icon size={16} className="kp-map__icon" aria-hidden="true" />
                <span className="kp-map__name">{c.name}</span>
                <span className="kp-map__second">{c.what}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {connections.length > FIRST ? (
        <Button kind="ghost" size="sm" onClick={() => setAll(!all)} aria-expanded={all}>
          {all ? 'Show fewer' : `Show all ${connections.length}`}
        </Button>
      ) : null}
    </section>
  );
}

/**
 * What a large cluster's map asked for on top of its own answer (MapView.tsx): the pods of the picked
 * node or app, or the nodes of the open group.
 */
export interface Extra {
  /** Null while they load, undefined when all pods are on the map. */
  pods?: readonly MapPod[] | null;
  /** There are more than the ones that came. */
  more: boolean;
  failed: { what: 'pods' | 'nodes'; retry: () => void; trying: boolean } | null;
}

function NotLoaded({ what, retry, trying }: NonNullable<Extra['failed']>) {
  return (
    <p className="kp-map__hint" role="alert">
      {`The ${what} could not be loaded.`}{' '}
      <Button kind="ghost" size="sm" disabled={trying} onClick={retry}>
        {trying ? 'Trying again…' : 'Try again'}
      </Button>
    </p>
  );
}

/** The pods of a node or app in a large cluster, whose map draws none of the healthy ones. */
function PodSquares({ pods, onPick }: { pods: readonly MapPod[]; onPick: (id: PartId) => void }) {
  const onClick = (event: MouseEvent<HTMLDivElement>) => {
    const part = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-part]')?.dataset.part : undefined;
    if (part) onPick(part as PartId);
  };
  return (
    <PartTabIndex.Provider value={0}>
      <div className="kp-map__squares" role="group" aria-label="Pods" onClick={onClick}>
        {pods.map((pod) => (
          <PodSquare key={podId(pod)} pod={pod} />
        ))}
      </div>
    </PartTabIndex.Provider>
  );
}

/** What to say about a part that the answer does not hold: that it has gone only when core would have it. */
function Gone({ index, pick }: { index: MapIndex; pick: PartId }) {
  const { synced, omitted, unread, behind } = index.map;
  const kind = partKind(pick);
  const left = { pod: omitted.pods, app: omitted.apps, node: omitted.nodes, group: omitted.groups, way: omitted.ways, guard: omitted.guards, setting: omitted.selections }[kind];
  if (!synced) return <p>KubePulse has not read this part yet.</p>;
  if (left > 0) return <p>The map of a cluster this size does not hold every part. Look for it in Workloads or Nodes.</p>;
  if (kind === 'setting') return <p>No open finding says that an upgrade changes which nodes it picks.</p>;
  if (unread.length > 0) return <p>Not on the map. KubePulse could not read every kind of part.</p>;
  if (behind) return <p>Not on the map, which is out of date.</p>;
  // The map draws what runs: a pod or Job that is done is not on it, although the cluster can still have it.
  if (kind === 'pod') return <p>This pod has finished or was deleted.</p>;
  if (parseObjectKey(partKey(pick))?.kind === 'Job') return <p>This Job has finished or was deleted.</p>;
  return <p>No longer in the cluster.</p>;
}

function nameOf(pick: PartId): string {
  const key = partKey(pick);
  if (partKind(pick) === 'node' || partKind(pick) === 'group') return key;
  return partKind(pick) === 'pod' ? key.slice(key.indexOf('/') + 1) : appName(key.replace(/#.*$/, ''));
}

export interface MapDetailsProps {
  index: MapIndex;
  pick: PartId;
  extra: Extra;
  /** The filters hide the picked part; this shows it. */
  onShow: (() => void) | null;
  onPick: (id: PartId | null) => void;
  /** The sheet below `md` comes after the whole list, so the focus goes to it; beside the map it stays on the part. */
  takesFocus: boolean;
}

/**
 * The details of the picked part (docs/specs/ui-design.md, "Cluster map"): what it is, its state, what
 * is wrong as core stored it, and what it is connected to. It never names a cause of its own.
 */
export function MapDetails({ index, pick, extra, onShow, onPick, takesFocus }: MapDetailsProps) {
  const details = detailsOf(index, pick);
  const { pods, more, failed } = extra;
  const headingId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const now = useNow(10_000);

  // An entry of "Connected to" leads to another part and is gone itself: its name takes the focus.
  const followed = useRef(false);
  const follow = (id: PartId) => {
    followed.current = true;
    onPick(id);
  };
  useEffect(() => {
    if (followed.current || takesFocus) heading.current?.focus({ preventScroll: true });
    followed.current = false;
  }, [pick, takesFocus]);

  const incident = details?.incidents[0];
  const finding = details?.findings[0];
  return (
    <section className="kp-map__details-body" aria-labelledby={headingId}>
      <div className="kp-map__details-head">
        <h2 ref={heading} id={headingId} tabIndex={-1} className="kp-map__details-title">
          {details?.name ?? nameOf(pick)}
        </h2>
        <Button kind="ghost" size="sm" hasIconOnly renderIcon={Close} iconDescription="Close" tooltipAlignment="end" onClick={() => onPick(null)} />
      </div>
      {details ? (
        <>
          <p className="kp-map__second">{details.what}</p>
          {details.state ? (
            <p className="kp-map__state">
              <StateLabel {...details.state} />
              {details.reason ? <Mono>{details.reason}</Mono> : null}
            </p>
          ) : null}
          {onShow ? (
            <p className="kp-map__hint">
              The filters hide this part.{' '}
              <Button kind="ghost" size="sm" onClick={onShow}>
                Clear the filters
              </Button>
            </p>
          ) : null}
          {details.sentence ? <p>{details.sentence}</p> : null}
          {details.message ? <p className="kp-map__message">{details.message}</p> : null}
          {incident ? <StoredIncident key={incident.id} incident={incident} /> : null}
          {details.noIncident ? <p className="kp-map__hint">No incident yet.</p> : null}
          {finding ? <StoredFinding key={finding.id} finding={finding} /> : null}
          <MoreStored details={details} />
          <KeyValueList
            label="Facts"
            items={details.facts.map((fact) => ({
              label: fact.label,
              value: fact.as === 'time' ? <Timestamp iso={fact.value} relativeTo={now} /> : fact.as === 'mono' ? <Mono>{fact.value}</Mono> : fact.value,
            }))}
          />
          {pods === undefined ? null : (
            <section>
              <h3 className="kp-map__heading">Pods</h3>
              {failed?.what === 'pods' ? (
                <NotLoaded {...failed} />
              ) : pods === null ? (
                <SkeletonText className="kp-map__waiting" />
              ) : pods.length === 0 ? (
                <p className="kp-map__hint">{index.podsRead ? 'None' : 'KubePulse has not read the pods.'}</p>
              ) : (
                <PodSquares pods={pods} onPick={follow} />
              )}
              {more ? <p className="kp-map__hint">{`Only the first ${pods?.length} are here, those that need attention before the others.`}</p> : null}
            </section>
          )}
          {failed?.what === 'nodes' && partKind(pick) === 'group' ? <NotLoaded {...failed} /> : null}
          <Connections key={pick} connections={details.connections} onPick={follow} />
          {details.page ? (
            <Link as={RouterLink} to={details.page.to} className="kp-map__page">
              {details.page.label}
            </Link>
          ) : null}
        </>
      ) : (
        <Gone index={index} pick={pick} />
      )}
    </section>
  );
}
