/**
 * The parts of the map: squares, blocks, boxes and the cards of the left lane. Each is a real button
 * with a full name; `data-part` says what a click picks, `data-anchor` what lights up and where lines
 * end, and `data-box`, `data-block`, `data-square` and `data-card` what glides (mapMotion.ts).
 */
import {
  Application,
  Checkmark,
  Close,
  Earth,
  InProgress,
  KubernetesControlPlaneNode,
  KubernetesWorkerNode,
  Network_4,
  Security,
  SettingsAdjust,
  type CarbonIconType,
} from '@carbon/icons-react';
import { memo, useContext, type ReactNode } from 'react';

import type { MapApp, MapGuard, MapNode, MapPod, MapSelection, MapWay } from '../../api/types';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { count } from '../../lib/format';
import { podId, settingId, type Block, type Box, type PartId } from './mapModel';
import { versionWords } from './mapRelations';
import {
  appLabel,
  appPartName,
  appSign,
  findingSign,
  groupName,
  guardKind,
  guardLabel,
  guardName,
  needWords,
  nodeLabel,
  nodeName,
  nodeSign,
  podName,
  podSign,
  settingName,
  settingSentence,
  wayLabel,
  wayName,
  wayReady,
  wayTitle,
  type Label,
  type Look,
} from './mapWords';
import { PartTabIndex, PodsRead } from './partContext';

function usePart() {
  return { type: 'button', tabIndex: useContext(PartTabIndex) } as const;
}

/** The sign in a square: a shape for every state but Ready and Leaving. */
export function LookSign({ look }: { look: Look }) {
  switch (look) {
    case 'bad':
      return <Close size={20} aria-hidden="true" />;
    case 'busy':
      return <InProgress size={16} aria-hidden="true" />;
    case 'done':
      return <Checkmark size={20} aria-hidden="true" />;
    case 'held':
      return <span aria-hidden="true">!</span>;
    default:
      return null;
  }
}

export const PodSquare = memo(function PodSquare({ pod }: { pod: MapPod }) {
  const part = usePart();
  const { look } = podSign(pod);
  const id = podId(pod);
  return (
    <button {...part} className={`kp-map__square kp-map__square--${look}`} data-part={id} data-square={id} aria-label={podName(pod)}>
      <LookSign look={look} />
    </button>
  );
});

const NodeSquare = memo(function NodeSquare({ node }: { node: MapNode }) {
  const part = usePart();
  const { look } = nodeSign(node);
  const id: PartId = `node:${node.name}`;
  return (
    <button {...part} className={`kp-map__square kp-map__square--big kp-map__square--${look}`} data-part={id} data-square={id} aria-label={nodeName(node, useContext(PodsRead))}>
      <LookSign look={look} />
    </button>
  );
});

const AppSquare = memo(function AppSquare({ app }: { app: MapApp }) {
  const part = usePart();
  const { look } = appSign(app);
  const id: PartId = `app:${app.key}`;
  return (
    <button {...part} className={`kp-map__square kp-map__square--big kp-map__square--${look}`} data-part={id} data-square={id} aria-label={appPartName(app.key, app, undefined, useContext(PodsRead))}>
      <LookSign look={look} />
    </button>
  );
});

/**
 * A name that grows when the map is zoomed out. It stands in a block of fixed size, which the browser
 * lays out on its own: a grid item cannot be one, so there is one more element than it seems to need.
 */
export function Grows({ children }: { children: string }) {
  return (
    <span className="kp-map__grows">
      <span>{children}</span>
    </span>
  );
}

/** The sign of a part's worst open finding; its name is in the button's. */
function FindingSign({ findings }: { findings: MapApp['findings'] }) {
  const severity = findingSign(findings);
  return severity ? <SeverityLabel severity={severity} className="kp-map__severity" /> : null;
}

const same = (a: readonly unknown[], b: readonly unknown[]) => a.length === b.length && a.every((item, i) => item === b[i]);
const sameBlock = (a: Block, b: Block) => a.id === b.id && a.app === b.app && same(a.pods, b.pods);
const sameBlocks = (a: readonly Block[], b: readonly Block[]) => a.length === b.length && a.every((block, i) => sameBlock(block, b[i]!));

const BlockView = memo(
  function BlockView({ block, where }: { block: Block; where: string }) {
    const part = usePart();
    const read = useContext(PodsRead);
    const label = block.app ? appLabel(block.app) : null;
    const severity = block.app ? findingSign(block.app.findings) : null;
    const signs =
      label || severity ? (
        <>
          {label ? <StateLabel {...label} /> : null}
          {severity ? <SeverityLabel severity={severity} className="kp-map__severity" /> : null}
        </>
      ) : null;
    return (
      <div className="kp-map__block" data-block={block.id}>
        <button {...part} className={`kp-map__app${signs ? ' kp-map__app--signs' : ''}`} data-part={`app:${block.key}`} data-anchor={block.id} aria-label={appPartName(block.key, block.app, { pods: block.pods, where }, read)}>
          {signs ? (
            <>
              <span className="kp-map__name">{block.name}</span>
              {signs}
            </>
          ) : (
            block.name
          )}
        </button>
        {block.pods.length > 0 ? (
          <div className="kp-map__squares">
            {block.pods.map((pod) => (
              <PodSquare key={podId(pod)} pod={pod} />
            ))}
          </div>
        ) : (
          <span className="kp-map__none">{read ? 'No pods' : 'Pods not read'}</span>
        )}
      </div>
    );
  },
  (a, b) => a.where === b.where && sameBlock(a.block, b.block),
);

function whereOf(box: Box): string {
  if (box.kind === 'node' || box.kind === 'gone' || box.kind === 'unread') return `on ${box.title}`;
  return box.kind === 'waiting' ? 'without a node' : 'all of them';
}

/** The blocks of a box, those of the system under their own heading. */
export function Blocks({ box }: { box: Box }) {
  const where = whereOf(box);
  return (
    <>
      {box.blocks.length > 0 ? (
        <div className="kp-map__blocks">
          {box.blocks.map((block) => (
            <BlockView key={block.id} block={block} where={where} />
          ))}
        </div>
      ) : null}
      {box.system.length > 0 ? (
        <div className="kp-map__system">
          <p className="kp-map__heading">System parts</p>
          <div className="kp-map__blocks">
            {box.system.map((block) => (
              <BlockView key={block.id} block={block} where={where} />
            ))}
          </div>
        </div>
      ) : null}
      {box.nodes.length + box.apps.length > 0 ? (
        <div className="kp-map__squares kp-map__squares--big">
          {box.nodes.map((node) => (
            <NodeSquare key={node.name} node={node} />
          ))}
          {box.apps.map((app) => (
            <AppSquare key={app.key} app={app} />
          ))}
        </div>
      ) : null}
    </>
  );
}

const KIND_OF_BOX: Readonly<Record<Box['kind'], string>> = {
  node: 'Node',
  gone: 'No longer in the cluster',
  unread: 'KubePulse has not read this node',
  waiting: 'Not on a node yet',
  empty: 'Every namespace',
  namespace: 'Namespace',
  zone: '',
};

/** What a box says below its name when it is neither a node nor a group. */
function secondOf(box: Box): string {
  if (box.nodes.length > 0) return count(box.nodes.length, 'node');
  if (box.apps.length > 0) return count(box.apps.length, 'app');
  // Only the scheduler can say that no node fits; a new pod just has not been given one.
  const unfit = box.kind === 'waiting' && [...box.blocks, ...box.system].some((block) => block.pods.some((pod) => pod.state === 'unschedulable'));
  return unfit ? 'No node fits these pods yet' : KIND_OF_BOX[box.kind];
}

function Head({ icon: Icon, name, second, label, children }: { icon: CarbonIconType; name: string; second: ReactNode; label: Label | null; children?: ReactNode }) {
  return (
    <>
      <Icon size={20} className="kp-map__icon" aria-hidden="true" />
      <span className="kp-map__title">
        <Grows>{name}</Grows>
      </span>
      {children}
      <span className="kp-map__second">
        <span>{second}</span>
        {label ? <StateLabel {...label} /> : null}
      </span>
    </>
  );
}

/** The name of a box. A node and a group of nodes can be picked; a namespace is only a heading. */
export function BoxHead({ box }: { box: Box }) {
  const part = usePart();
  const read = useContext(PodsRead);
  const { node, group } = box;
  if (node) {
    return (
      <button {...part} className="kp-map__head" data-part={`node:${node.name}`} data-anchor={box.id} aria-label={nodeName(node, read)}>
        <Head icon={node.control_plane ? KubernetesControlPlaneNode : KubernetesWorkerNode} name={node.name} second={node.version ?? 'Version not reported'} label={nodeLabel(node)}>
          <FindingSign findings={node.findings} />
        </Head>
      </button>
    );
  }
  if (group) {
    const label: Label | null = group.attention_nodes > 0 ? { state: 'investigate', label: needWords(group.attention_nodes) } : null;
    return (
      <button {...part} className="kp-map__head" data-part={`group:${group.key}`} data-anchor={box.id} aria-label={groupName(group)}>
        <Head icon={KubernetesWorkerNode} name={box.title} second={count(group.nodes, 'node')} label={label} />
      </button>
    );
  }
  return (
    <div className="kp-map__head" data-anchor={box.id}>
      <Head icon={box.kind === 'zone' || box.kind === 'gone' || box.kind === 'unread' ? KubernetesWorkerNode : Application} name={box.title} second={secondOf(box)} label={null} />
    </div>
  );
}

/** The counts of a zone and pool in a very large cluster. */
function GroupCounts({ box }: { box: Box }) {
  const { group } = box;
  if (!group) return null;
  const rows: [string, string][] = [
    ['Ready', `${group.nodes_ready.toLocaleString('en')} of ${group.nodes.toLocaleString('en')}`],
    ...(group.upgraded === null ? [] : [['Upgraded', `${group.upgraded.toLocaleString('en')} of ${group.nodes.toLocaleString('en')}`] as [string, string]]),
    ...(group.cordoned > 0 ? [['Cordoned', group.cordoned.toLocaleString('en')] as [string, string]] : []),
    ['Pods', group.pods.toLocaleString('en')],
    ['Versions', versionWords(group.versions)],
  ];
  return (
    <dl className="kp-map__counts">
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The name of a box for screen readers. */
function boxName({ kind, title }: Box): string {
  if (kind === 'node') return `Node ${title}`;
  if (kind === 'gone' || kind === 'unread') return `Node ${title}, ${kind === 'gone' ? 'no longer in the cluster' : 'not read'}`;
  return kind === 'namespace' ? `Namespace ${title}` : title;
}

const sameBox = (a: Box, b: Box) =>
  a === b ||
  (a.id === b.id && a.title === b.title && a.node === b.node && a.group === b.group && sameBlocks(a.blocks, b.blocks) && sameBlocks(a.system, b.system) && same(a.nodes, b.nodes) && same(a.apps, b.apps));

export const BoxView = memo(
  function BoxView({ box }: { box: Box }) {
    const open = box.group !== null && box.nodes.length > 0;
    return (
      <div className={`kp-map__box${open ? ' kp-map__box--open' : ''}`} role="group" aria-label={boxName(box)} data-box={box.id}>
        <BoxHead box={box} />
        <GroupCounts box={box} />
        <Blocks box={box} />
      </div>
    );
  },
  (a, b) => sameBox(a.box, b.box),
);

// ------------------------------------------------------------------ the left lane

interface CardProps {
  id: PartId;
  icon: CarbonIconType;
  title: string;
  second: string;
  name: string;
  label?: Label | null;
  findings?: MapApp['findings'];
  /** A part can have two cards: one in "Needs attention" and its own. */
  card?: string;
}

function Card({ id, icon: Icon, title, second, name, label, findings, card = id }: CardProps) {
  const part = usePart();
  return (
    <button {...part} className="kp-map__card" data-part={id} data-card={card} aria-label={name}>
      <Icon size={16} className="kp-map__icon" aria-hidden="true" />
      <span className="kp-map__name">
        <Grows>{title}</Grows>
      </span>
      {findings ? <FindingSign findings={findings} /> : null}
      <span className="kp-map__second">{second}</span>
      {label ? <StateLabel {...label} /> : null}
    </button>
  );
}

const inNamespace = (namespace: string, words: string) => (namespace ? `${namespace}, ${words}` : words.charAt(0).toUpperCase() + words.slice(1));

export const WayCard = memo(function WayCard({ way }: { way: MapWay }) {
  return (
    <Card
      id={`way:${way.key}`}
      icon={way.kind === 'Ingress' ? Earth : Network_4}
      title={wayTitle(way)}
      second={inNamespace(way.namespace, wayReady(way))}
      name={wayName(way)}
      label={wayLabel(way)}
      findings={way.findings}
    />
  );
});

export const GuardCard = memo(function GuardCard({ guard }: { guard: MapGuard }) {
  return (
    <Card
      id={`guard:${guard.key}`}
      icon={Security}
      title={guard.name}
      second={inNamespace(guard.namespace, guardKind(guard).toLowerCase())}
      name={guardName(guard)}
      label={guardLabel(guard)}
      findings={guard.findings}
    />
  );
});

export const SettingCard = memo(function SettingCard({ setting }: { setting: MapSelection }) {
  return (
    <Card id={settingId(setting)} icon={SettingsAdjust} title={setting.name} second={settingSentence(setting)} name={settingName(setting)} findings={[setting.finding]} />
  );
});

/** An entry of "Needs attention" in a large cluster. */
export const NeedCard = memo(function NeedCard({ id, title, second, label }: { id: PartId; title: string; second: string; label: Label | null }) {
  const icon = id.startsWith('node:') ? KubernetesWorkerNode : id.startsWith('app:') ? Application : id.startsWith('guard:') ? Security : Network_4;
  return <Card id={id} card={`needs ${id}`} icon={icon} title={title} second={second} name={`${title}, ${second}${label ? `: ${label.label}` : ''}`} label={label} />;
});
