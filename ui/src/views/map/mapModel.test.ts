import { readFileSync } from 'node:fs';

import { describe, expect, it } from 'vitest';

import type { ClusterMap, MapFinding, MapIncident } from '../../api/types';
import { beforeS1, clusterMap, manyNodes, midUpgrade, reduced, type MapSpec } from '../../test/mapFixtures';
import {
  arrange,
  choicesSearch,
  columnsFor,
  findPart,
  holdBox,
  indexMap,
  leftOut,
  MOST_CARDS,
  owningApp,
  readChoices,
  shortLane,
  SIZES,
  statusWords,
  unreadWords,
  type Box,
  type MapChoices,
  type Picture,
} from './mapModel';
import { connectedParts, detailsOf, findParts, linesOf, litAnchors } from './mapRelations';
import { appPartName, causeWords, guardLabel, guardSentence, nodeLabel, nodeName, podName, podReason, podSign, POD_STATES, stateSign, wayLabel, wayReady, withoutSecretNames } from './mapWords';
import { ZOOM } from './useZoomPan';

const ALL: MapChoices = { by: 'node', namespace: '', system: true, problems: false, connections: false, pick: null };
const webIncident: MapIncident = { id: 'i_web', type: 'image_pull', severity: 'critical' };
const nodeIncident: MapIncident = { id: 'i_node', type: 'node_down', severity: 'high' };
const budgetFinding: MapFinding = { id: 'f_pdb', kb_id: 'readiness-pdb-blocks-drain', severity: 'medium' };
const s1Finding: MapFinding = { id: 'f_s1', kb_id: 'k8s-1.24-kubeadm-master-label-removed', severity: 'critical' };
const mid = midUpgrade('', { webIncident, nodeIncident, budgetFinding, rolloutId: 'r_1' });

const WEB = 'apps/Deployment/shop/web';
const PINNED = 'apps/StatefulSet/kp-e2e/pinned';
const BUDGET = 'guard:policy/PodDisruptionBudget/kp-e2e/pinned';

function look(spec: MapSpec | ClusterMap, choices: Partial<MapChoices> = {}) {
  const index = indexMap('revision' in spec ? spec : clusterMap(spec));
  const picture = arrange(index, { ...ALL, ...choices });
  const lines = (pick: MapChoices['pick'] = null, connections = false) =>
    linesOf(index, picture, { connections }, pick ? litAnchors(picture, connectedParts(index, pick)) : null);
  return { index, picture, lines };
}

const box = (picture: Picture, id: string): Box => {
  const found = picture.boxes.find((b) => b.id === id);
  if (!found) throw new Error(`no box ${id}: ${picture.boxes.map((b) => b.id).join(', ')}`);
  return found;
};
const podNames = (b: Box, app: string) => [...b.blocks, ...b.system].find((x) => x.key === app)?.pods.map((p) => p.name) ?? [];

describe('words and signs', () => {
  it.each(POD_STATES)('a %s pod has a word and a shape', (state) => {
    const sign = stateSign(state);
    expect(sign.word).toMatch(/^[A-Z][a-z ]+$/);
    // What needs somebody always carries a sign, so it never rests on colour alone.
    if (['failing', 'not_ready', 'unschedulable'].includes(state)) expect(sign.look).toBe('bad');
    if (state === 'blocked') expect(sign.look).toBe('held');
    if (state === 'ready') expect(sign.look).toBe('ready');
  });

  it.each([
    ['ImagePullBackOff', 'Image cannot be pulled'],
    ['CrashLoopBackOff', 'Keeps crashing'],
    ['OOMKilled', 'Ran out of memory'],
    ['CreateContainerConfigError', 'A setting it needs is missing or wrong'],
  ])('%s reads "%s"', (reason, word) => {
    expect(podSign({ state: 'failing', reason }).word).toBe(word);
    expect(podReason({ state: 'failing', reason })).toBeNull();
  });

  it('shows a reason it has no word for as it is', () => {
    expect(podSign({ state: 'failing', reason: 'CreateContainerError' }).word).toBe('Failing');
    expect(podReason({ state: 'failing', reason: 'CreateContainerError' })).toBe('CreateContainerError');
  });

  it('names a pod by what it is, where, and in which state', () => {
    const { index } = look(mid);
    const pods = index.podsOfApp.get(WEB) ?? [];
    expect(pods.map(podName)).toEqual(expect.arrayContaining(['Pod of web on worker: image cannot be pulled', 'Pod of web on worker3: ready']));
    expect(podName(index.podsOfApp.get('apps/Deployment/data/reports')![0]!)).toBe('Pod of reports without a node: no node found');
  });

  it('labels nodes, ways and guards only when there is something to say', () => {
    const { index } = look(mid);
    expect([...index.nodes.values()].map((n) => nodeLabel(n)?.label)).toEqual(['Upgraded', 'Upgraded', 'Not ready', 'Draining']);
    expect(index.map.ways.filter((w) => wayLabel(w)).map((w) => [w.name, wayLabel(w)!.label])).toEqual([['reports', 'Nothing answers']]);
    expect(index.map.guards.map((g) => guardLabel(g)?.label ?? null)).toEqual(['Only one pod answers', 'Holds up worker3', null]);
  });

  it('says of an Ingress with several services that one of them does not answer', () => {
    const down = { node: 'a', state: 'failing' } as const;
    const ingress = (services: string[], missing: string[] = []) =>
      look({
        nodes: [{ name: 'a' }],
        apps: [{ key: WEB, pods: [down] }, { key: 'apps/Deployment/shop/cart', pods: [{ node: 'a' }] }],
        ways: [
          { key: 'networking.k8s.io/Ingress/shop/shop', services, missing },
          { key: '/Service/shop/web', apps: [WEB] },
          { key: '/Service/shop/cart', apps: ['apps/Deployment/shop/cart'] },
        ],
      }).index.ways.get('networking.k8s.io/Ingress/shop/shop')!;
    expect(wayLabel(ingress(['/Service/shop/web']))?.label).toBe('Nothing answers');
    expect(wayLabel(ingress(['/Service/shop/web', '/Service/shop/cart']))?.label).toBe('A service does not answer');
    expect(wayLabel(ingress([], ['/Service/shop/old']))?.label).toBe('Its service is missing');
    expect(wayLabel(ingress(['/Service/shop/cart'], ['/Service/shop/old']))?.label).toBe('A service is missing');
  });

  it('says that a node cannot be drained, not that its drain waits: it may only be cordoned', () => {
    const { index } = look(mid);
    expect(guardSentence(index.guards.get('policy/PodDisruptionBudget/kp-e2e/pinned')!)).toBe('Allows no pod to go, so worker3 cannot be drained.');
    expect(detailsOf(index, 'pod:kp-e2e/pinned-0')?.sentence).toBe('The budget pinned allows no pod to go, so worker3 cannot be drained.');
    expect(detailsOf(index, BUDGET)?.connections).toContainEqual({ id: 'node:worker3', name: 'worker3', what: 'Node, cannot be drained' });
  });

  it('keeps quiet about a budget in the middle of a drain', () => {
    const { index, lines } = look({
      nodes: [{ name: 'a', cordoned: true }, { name: 'b' }],
      apps: [{ key: WEB, pods: [{ node: 'a' }, { node: 'b', state: 'starting' }] }],
      guards: [{ key: 'policy/PodDisruptionBudget/shop/web', apps: [WEB], allowed: 0 }],
    });
    expect(index.map.guards[0]).toMatchObject({ state: 'none_now', attention: null });
    expect(guardLabel(index.map.guards[0]!)).toBeNull();
    expect(lines()).toEqual([]);
  });
});

describe('stored texts', () => {
  const trigger = '. Likely trigger: change c_1 at 2026-12-27T18:15:41Z by helm (env web: ~DB)';

  it('gives the cause of a configuration error without the message, which can name a Secret in any wording', () => {
    const rule = 'A referenced ConfigMap or Secret (or a key in it) is missing';
    for (const message of ['Error: secret "db" not found', "Error: couldn't find key pw in Secret shop/db", 'object "shop"/"db" not registered', 'db: some new wording']) {
      expect(causeWords('config_error', `${rule}: ${message}${trigger}`)).toBe(`Likely cause: a referenced ConfigMap or Secret (or a key in it) is missing${trigger}`);
      expect(causeWords('config_error', `${rule}: ${message}`)).toBe('Likely cause: a referenced ConfigMap or Secret (or a key in it) is missing');
    }
  });

  it('keeps every other cause as core stored it', () => {
    const cause = `The image or tag doesn't exist: registry.example/web:v2${trigger}`;
    expect(causeWords('image_pull', cause)).toBe(`Likely cause: the image or tag doesn't exist: registry.example/web:v2${trigger}`);
  });

  it('leaves the names of Secrets out of any other text', () => {
    expect(withoutSecretNames('image web: a → b; changed: spec.template.spec.imagePullSecrets[pull-new], spec.template.spec.imagePullSecrets[pull-old]')).toBe(
      'image web: a → b; changed: spec.template.spec.imagePullSecrets, spec.template.spec.imagePullSecrets',
    );
    // A volume often has the name of the Secret it holds.
    expect(withoutSecretNames('changed: spec.template.spec.volumes[db-password].secret.secretName')).toBe('changed: spec.template.spec.volumes.secret.secretName');
    expect(withoutSecretNames('secret "db" not found')).toBe('secret not found');
    expect(withoutSecretNames('secrets "db.v2" is forbidden')).toBe('secrets is forbidden');
    // Core cuts long messages, so the closing quote can be missing.
    expect(withoutSecretNames('Error: secret "a-very-long-na…. Likely trigger: change c_1')).toBe('Error: secret. Likely trigger: change c_1');
    expect(withoutSecretNames("couldn't find key pw in Secret shop/db.v2. Then more")).toBe("couldn't find key pw in Secret. Then more");
    expect(withoutSecretNames('MountVolume.SetUp failed for volume "v" : object "shop"/"db" not registered')).toBe('MountVolume.SetUp failed for volume "v" : object not registered');
    expect(withoutSecretNames('Unable to retrieve some image pull secrets (regcred, other); attempting')).toBe('Unable to retrieve some image pull secrets; attempting');
    expect(withoutSecretNames('configmap "app-settings" not found')).toBe('configmap "app-settings" not found');
  });
});

describe('lines', () => {
  it('are drawn for problems only', () => {
    const { lines } = look(mid);
    expect(lines().map((l) => [l.from, l.to, l.tone])).toEqual([
      ['way:/Service/data/reports', 'waiting|apps/Deployment/data/reports', 'error'],
      [BUDGET, `node:worker3|${PINNED}`, 'caution'],
    ]);
  });

  it('show the nodes a setting would lose, dashed', () => {
    const { lines, index } = look(beforeS1(s1Finding));
    expect(lines()).toEqual([expect.objectContaining({ from: 'setting:crd.projectcalico.org/BGPPeer//peer-with-route-reflectors#spec.peerSelector', to: 'node:cp-1', tone: 'error', lost: true })]);
    const details = detailsOf(index, findPart(index, 'setting:crd.projectcalico.org/BGPPeer//peer-with-route-reflectors')!)!;
    expect(details.sentence).toBe('Picks 1 node today, none after the upgrade to 1.24.');
    expect(details.connections).toEqual([{ id: 'node:cp-1', name: 'cp-1', what: 'Node, would be lost' }]);
  });

  it('lead to the picked part, and the other ones step back', () => {
    const { lines, index } = look(mid);
    const failing = index.map.pods.find((p) => p.state === 'failing')!;
    const drawn = lines(`pod:shop/${failing.name}`);
    expect(drawn.filter((l) => !l.dim).map((l) => [l.from, l.to])).toEqual([
      ['way:/Service/shop/web', `node:worker|${WEB}`],
      ['way:networking.k8s.io/Ingress/shop/shop', 'way:/Service/shop/web'],
    ]);
    expect(drawn.filter((l) => l.dim)).toHaveLength(2);
  });

  it('add the rest only when asked for', () => {
    const { lines } = look(mid);
    const all = lines(null, true);
    expect(all.length).toBeGreaterThan(8);
    expect(all.filter((l) => l.tone === 'quiet').length).toBe(all.length - 2);
  });
});

describe('what a picked part is connected to', () => {
  it.each([
    [`app:${WEB}`, ['node:worker', 'node:worker2', 'node:worker3', 'way:/Service/shop/web', 'way:networking.k8s.io/Ingress/shop/shop']],
    ['way:networking.k8s.io/Ingress/shop/shop', ['app:apps/Deployment/shop/cart', `app:${WEB}`, 'way:/Service/shop/cart', 'way:/Service/shop/web']],
    [BUDGET, [`app:${PINNED}`, 'node:worker3', 'pod:kp-e2e/pinned-0']],
    ['guard:admissionregistration.k8s.io/ValidatingWebhookConfiguration//order-check', ['app:apps/Deployment/payments/order-check', 'way:/Service/payments/order-check']],
  ] as const)('%s', (pick, expected) => {
    const { index } = look(mid);
    const lit = [...connectedParts(index, pick)].filter((id) => id !== pick && (!id.startsWith('pod:') || id === 'pod:kp-e2e/pinned-0'));
    expect(lit.sort()).toEqual([...expected].sort());
  });

  it('lights the names of an app only where one of its lit pods stands', () => {
    const { index, picture } = look(mid);
    const anchors = litAnchors(picture, connectedParts(index, 'node:worker3'));
    expect(anchors.has(`node:worker3|${WEB}`)).toBe(true);
    expect(anchors.has(`node:worker|${WEB}`)).toBe(false);
    expect(anchors.has(BUDGET)).toBe(true);
  });
});

describe('the details', () => {
  it('name no cause where core stored no incident', () => {
    const without = look({ nodes: [{ name: 'a' }], apps: [{ key: WEB, pods: [{ node: 'a', state: 'failing', reason: 'CrashLoopBackOff' }] }] });
    const pod = without.index.map.pods[0]!;
    const details = detailsOf(without.index, `pod:shop/${pod.name}`)!;
    expect(details).toMatchObject({ noIncident: true, incidents: [], findings: [], sentence: null, state: { label: 'Keeps crashing' }, reason: 'CrashLoopBackOff' });
    expect(details.page).toEqual({ label: 'Open web', to: '/workloads/shop/Deployment/web' });
  });

  it("point to the app's stored incident, and to the node's when the node does not answer", () => {
    const { index } = look(mid);
    const pods = index.podsOfApp.get(WEB)!;
    const failing = detailsOf(index, `pod:shop/${pods.find((p) => p.state === 'failing')!.name}`)!;
    expect(failing.incidents).toEqual([{ ...webIncident, about: 'Deployment web' }]);
    expect(failing.noIncident).toBe(false);
    const onLostNode = detailsOf(index, `pod:shop/${pods.find((p) => p.node === 'worker2')!.name}`)!;
    expect(onLostNode.incidents.map((i) => i.about)).toEqual(['Deployment web', 'Node worker2']);
  });

  it('say which budget holds a pod, in words core gave', () => {
    const { index } = look(mid);
    expect(detailsOf(index, 'pod:kp-e2e/pinned-0')).toMatchObject({
      state: { label: 'Cannot be moved' },
      sentence: 'The budget pinned allows no pod to go, so worker3 cannot be drained.',
      noIncident: false,
    });
    expect(detailsOf(index, BUDGET)!.connections.slice(0, 2)).toEqual([
      { id: 'node:worker3', name: 'worker3', what: 'Node, cannot be drained' },
      { id: 'pod:kp-e2e/pinned-0', name: 'pinned-0', what: 'Pod, cannot be moved' },
    ]);
  });

  it('are null for a part that is gone', () => {
    expect(detailsOf(look(mid).index, 'pod:shop/web-old')).toBeNull();
    expect(findPart(look(mid).index, 'node:worker9')).toBeNull();
  });
});

describe('arranging', () => {
  it('puts the control plane first, system parts last in a box, and pods without a node in a box of their own', () => {
    const { picture } = look(mid);
    expect(picture.boxes.map((b) => b.title)).toEqual(['control-plane', 'worker', 'worker2', 'worker3', 'Waiting for a node']);
    expect(box(picture, 'node:worker').blocks.map((b) => b.name)).toEqual(['api', 'order-check', 'batch', 'cart', 'db', 'web']);
    expect(box(picture, 'node:worker').system.map((b) => b.name)).toContain('kube-proxy');
    expect(box(picture, 'waiting').blocks[0]!.pods[0]!.state).toBe('unschedulable');
  });

  it('has a box per namespace by app, those of the system last', () => {
    const { picture } = look(mid, { by: 'app' });
    expect(picture.boxes.map((b) => b.title)).toEqual(['data', 'kp-e2e', 'payments', 'shop', 'kube-system', 'kubepulse-agent', 'kubepulse-system']);
    expect(box(picture, 'ns:data').blocks.map((b) => [b.name, b.pods.length])).toEqual([['nightly', 0], ['reports', 1]]);
    expect(box(picture, 'ns:kube-system').system).toEqual([]);
  });

  it('adds a new pod at the end of its block and moves nothing when a state changes or a pod goes', () => {
    const app = (pods: MapSpec['apps'][number]['pods']): MapSpec => ({ nodes: [{ name: 'a' }], apps: [{ key: WEB, pods }] });
    const first = look(app([{ node: 'a', name: 'web-m' }, { node: 'a', name: 'web-z' }])).picture;
    const second = look(app([{ node: 'a', name: 'web-m', state: 'failing' }, { node: 'a', name: 'web-z' }, { node: 'a', name: 'web-a', state: 'starting', minutesOld: 0 }])).picture;
    const third = look(app([{ node: 'a', name: 'web-z' }, { node: 'a', name: 'web-a', minutesOld: 0 }])).picture;
    expect(podNames(first.boxes[0]!, WEB)).toEqual(['web-m', 'web-z']);
    expect(podNames(second.boxes[0]!, WEB)).toEqual(['web-m', 'web-z', 'web-a']);
    expect(podNames(third.boxes[0]!, WEB)).toEqual(['web-z', 'web-a']);
  });

  it('keeps the box under the pointer as it is, with the newest states', () => {
    const spec = (pods: MapSpec['apps'][number]['pods']): MapSpec => ({ nodes: [{ name: 'a' }, { name: 'b' }], apps: [{ key: WEB, pods }] });
    const before = look(spec([{ node: 'a', name: 'web-1' }, { node: 'a', name: 'web-2' }, { node: 'b', name: 'web-3' }])).picture;
    const { index, picture: next } = look(spec([{ node: 'a', name: 'web-2', state: 'failing', reason: 'OOMKilled' }, { node: 'a', name: 'web-9', minutesOld: 0 }, { node: 'b', name: 'web-8', minutesOld: 0 }]));
    const held = holdBox(before, next, 'node:a', index);
    expect(box(held, 'node:a').blocks[0]!.pods.map((p) => [p.name, podSign(p).word])).toEqual([['web-1', 'Leaving'], ['web-2', 'Ran out of memory']]);
    expect(podNames(box(held, 'node:b'), WEB)).toEqual(['web-8']);
    // Nothing would move in it: the picture stays the very same one.
    expect(holdBox(before, before, 'node:a', index)).toBe(before);
    expect(holdBox(before, next, null, index)).toBe(next);
  });

  it('does not lose an app that has no pods and needs somebody', () => {
    const { picture } = look({ nodes: [{ name: 'a' }], apps: [{ key: WEB, pods: [], desired: 2, status: 'degraded' }] });
    expect(picture.boxes.map((b) => [b.title, b.blocks.length])).toEqual([['a', 0], ['Apps without pods', 1]]);
  });

  it('names a node that has left before its pods', () => {
    const { picture } = look({ nodes: [{ name: 'a' }], apps: [{ key: WEB, pods: [{ node: 'old', state: 'not_ready' }] }] });
    expect(picture.boxes.map((b) => [b.kind, b.title])).toEqual([['node', 'a'], ['gone', 'old']]);
  });
});

describe('what core has not read', () => {
  const cluster: MapSpec = {
    nodes: [{ name: 'a' }],
    apps: [{ key: WEB, pods: [], desired: 3 }],
    ways: [
      { key: 'networking.k8s.io/Ingress/shop/shop', services: ['/Service/shop/web'] },
      { key: '/Service/shop/web', apps: [WEB] },
    ],
    guards: [{ key: 'policy/PodDisruptionBudget/shop/web', apps: [WEB], allowed: 0 }],
    unread: ['pods'],
  };

  it('is never taken for "none": without the pods, nothing says that it has no pods', () => {
    const { index } = look(cluster);
    const service = index.ways.get('/Service/shop/web')!;
    expect([wayReady(service), wayLabel(service)]).toEqual(['pods not read', null]);
    expect(detailsOf(index, 'way:/Service/shop/web')).toMatchObject({ sentence: expect.stringMatching(/^KubePulse has not read everything behind it/), facts: expect.arrayContaining([{ label: 'Pods ready', value: 'Not known' }]) });
    expect(detailsOf(index, 'way:networking.k8s.io/Ingress/shop/shop')?.facts).toContainEqual({ label: 'Sends to', value: 'web' });
    expect(detailsOf(index, `app:${WEB}`)?.facts).toContainEqual({ label: 'Pods ready', value: 'Not known' });
    expect(detailsOf(index, 'node:a')?.facts).toContainEqual({ label: 'Pods', value: 'Not known' });
    expect(guardLabel(index.map.guards[0]!)).toBeNull();
    expect(nodeName(index.nodes.get('a')!, index.podsRead)).toBe('Node a: ready, pods not read');
    expect(appPartName(WEB, index.apps.get(WEB)!, { pods: [], where: 'all of them' }, index.podsRead)).toBe('App web in shop, all of them: pods not read');
  });

  it('is the same before the first list has come, and over once it has', () => {
    expect(look({ ...cluster, unread: [], synced: false }).index.podsRead).toBe(false);
    expect(look({ ...cluster, unread: [] }).index.podsRead).toBe(true);
    expect(look({ nodes: [{ name: 'a' }], apps: [{ key: WEB, pods: [{ node: 'a' }] }], synced: false }).index.podsRead).toBe(true);
  });

  it('is no sign that a node has left: without the nodes, a box says that KubePulse has not read it', () => {
    const { index, picture } = look({ nodes: [], apps: [{ key: WEB, pods: [{ node: 'a' }] }], unread: ['nodes'] });
    expect(picture.boxes.map((b) => [b.kind, b.title])).toEqual([['unread', 'a']]);
    const [pod] = index.pods.keys();
    expect(detailsOf(index, `pod:${pod}`)?.connections).toContainEqual({ id: 'node:a', name: 'a', what: 'Node, not read' });
  });
});

describe('filters', () => {
  it('leave one namespace, and say what they hide', () => {
    const { picture, index } = look(mid, { namespace: 'shop' });
    const { map } = index;
    expect(picture.boxes.map((b) => b.title)).toEqual(['worker', 'worker2', 'worker3']);
    expect(picture.lane.services.map((s) => s.name)).toEqual(['cart', 'db', 'web']);
    expect(picture.lane.guards).toEqual([]);
    expect(picture.hidden).toBeGreaterThan(0);
    expect(statusWords(map, picture.hidden)).toContain(`The filters hide ${picture.hidden} of them.`);
  });

  it('hide system parts, but never one that needs attention now', () => {
    const { picture } = look(mid, { system: false });
    expect(box(picture, 'node:worker').system).toEqual([]);
    expect(picture.lane.services.map((s) => s.name)).not.toContain('kube-dns');
    // kube-proxy fails on the node that does not answer.
    expect(box(picture, 'node:worker2').system.map((b) => b.name)).toContain('kube-proxy');
  });

  it('leave only problems, with what leads to them', () => {
    const { picture } = look(mid, { problems: true });
    expect(box(picture, 'node:worker').blocks.map((b) => [b.name, b.pods.length])).toEqual([['web', 1]]);
    expect(picture.lane.outside.map((w) => w.name)).toEqual(['shop']);
    expect(picture.lane.services.map((w) => w.name)).toEqual(['reports', 'kube-dns', 'cart', 'web']);
    expect(picture.hidden).toBe(0);
  });
});

describe('the address', () => {
  it('holds the view and reads it back', () => {
    const choices: MapChoices = { by: 'app', namespace: 'shop', system: false, problems: true, connections: true, pick: `app:${WEB}` };
    expect(choicesSearch(choices)).toBe(`?by=app&ns=shop&system=0&problems=1&connections=1&pick=app:${WEB}`);
    expect(readChoices(new URLSearchParams(choicesSearch(choices)))).toEqual(choices);
    expect(choicesSearch(ALL)).toBe('');
    expect(readChoices(new URLSearchParams('?by=x&pick=nothing'))).toEqual(ALL);
  });
});

describe('a workload that the map does not list by itself', () => {
  it('goes by its app: that of an operator, and a Job of a CronJob', () => {
    const map = clusterMap({ nodes: [], apps: [{ key: 'batch/CronJob/data/nightly', pods: [], workloads: ['batch/Job/data/nightly-29384'] }] });
    expect(owningApp(map, 'app:batch/Job/data/nightly-29384')).toBe('app:batch/CronJob/data/nightly');
    expect(owningApp(map, 'app:batch/CronJob/data/nightly')).toBe('app:batch/CronJob/data/nightly');
    expect(owningApp(map, 'app:batch/Job/data/other')).toBe('app:batch/Job/data/other');
    expect(owningApp(map, 'node:a')).toBe('node:a');
  });
});

describe('the status line', () => {
  it('counts what stands on its own', () => {
    const { map } = look(mid).index;
    expect(statusWords(map, 0)).toEqual(['Upgrade to 1.34: 2 of 4 nodes done.', expect.stringMatching(/^\d+ pods, 1 node and 1 service or ingress need attention\.$/), '1 part could hold up or break an upgrade.']);
  });

  it('says that nothing needs attention only when core read everything', () => {
    const quiet: MapSpec = { nodes: [{ name: 'a' }], apps: [{ key: WEB, pods: [{ node: 'a' }] }] };
    expect(statusWords(clusterMap(quiet), 0)).toEqual(['Nothing on the map needs attention now.']);
    expect(statusWords(clusterMap({ ...quiet, unread: ['ingresses.networking.k8s.io'] }), 0)).toEqual([]);
    expect(statusWords(clusterMap({ ...quiet, synced: false }), 0)).toEqual([]);
    expect(statusWords(clusterMap({ ...quiet, behind: { since: '2026-12-27T11:58:00Z', all: true, resources: [] } }), 0)).toEqual([]);
    expect(statusWords(clusterMap({ ...quiet, incidents: [nodeIncident] }), 0)).toEqual([]);
    const behind = (resources: string[]) => statusWords(clusterMap({ ...quiet, behind: { since: '2026-12-27T11:58:00Z', all: false, resources } }), 0);
    expect(behind(['nodes', 'pods'])).toEqual(['Nodes and Pods: as of 11:58:00 UTC.']);
    expect(behind(['deployments.apps', 'nodes', 'pods', 'services'])).toEqual(['4 kinds of part: as of 11:58:00 UTC.']);
    expect(unreadWords(['ingresses.networking.k8s.io'])).toBe('Ingresses could not be read, so ways from outside may be missing.');
  });
});

describe('a large cluster', () => {
  const whole = clusterMap(manyNodes(120));

  it('is one square per node in a box per zone and pool, problems listed first', () => {
    const { picture, index } = look(reduced(whole, 'nodes'));
    expect(picture.boxes.map((b) => b.title)).toEqual(['Zone a, pool general', 'Zone a, pool memory', 'Zone b, pool general', 'Zone b, pool memory', 'Zone c, pool general', 'Zone c, pool memory']);
    expect(picture.boxes.reduce((sum, b) => sum + b.nodes.length, 0)).toBe(120);
    expect(picture.lane.needs).toContain('node:ip-10-0-0-127');
    // An app stands for its pods, once.
    expect(picture.lane.needs.filter((id) => id.startsWith('pod:'))).toEqual([]);
    expect(new Set(picture.lane.needs).size).toBe(picture.lane.needs.length);
    expect(look(reduced(whole, 'nodes'), { by: 'app' }).picture.boxes[0]!.apps.length).toBeGreaterThan(0);
    expect(index.map.level).toBe('nodes');
  });

  it('is one box per group above that, and says what is left out', () => {
    const map = reduced(clusterMap(manyNodes(600, 20)), 'groups');
    const { picture } = look(map);
    expect(picture.boxes.map((b) => b.group?.nodes).reduce((a, b) => (a ?? 0) + (b ?? 0), 0)).toBe(600);
    expect(leftOut(map, picture)[0]).toEqual({ text: expect.stringMatching(/^[\d,]+ more apps: open Workloads$/), to: '/workloads' });
    expect(leftOut(map, picture, 1).at(-1)).toEqual({ text: '1 more node in the open group: open Nodes', to: '/nodes' });
  });

  it('counts with the numbers of the whole cluster, not with the parts that were sent', () => {
    const all = clusterMap(manyNodes(600, 20));
    const map = reduced(all, 'groups');
    const { pods, nodes } = all.totals.attention;
    // Whatever a limit left out, the sentence is the same.
    const words = statusWords({ ...map, nodes: [], apps: [], ways: [], pods: [] }, 0);
    expect(words).toEqual(statusWords(all, 0));
    expect(words).toContain(`${pods} pods and ${nodes} node need attention.`);
  });
});

describe('the left lane', () => {
  const { index, picture } = look(clusterMap(manyNodes(60)));
  const total = picture.lane.services.length;

  it('shows at most 40 services, and says how many more there are', () => {
    expect(total).toBeGreaterThan(MOST_CARDS);
    const short = shortLane(picture, null);
    expect(short.lane.services).toHaveLength(MOST_CARDS);
    expect(short.lane.more.services).toBe(total - MOST_CARDS);
    expect(leftOut(index.map, short)).toEqual([{ text: `${total - MOST_CARDS} more services or ingresses: choose a namespace, or find one by name`, to: null }]);
    // Still sorted by namespace and name, so none of them moves when another takes a place.
    const order = picture.lane.services.map((s) => s.key);
    const places = short.lane.services.map((s) => order.indexOf(s.key));
    expect(places).toEqual([...places].sort((a, b) => a - b));
  });

  it('always shows those that need attention, and what the picked part is connected to', () => {
    const service = [...picture.lane.services].sort((a, b) => a.apps.reduce((n, x) => n + x.pods, 0) - b.apps.reduce((n, x) => n + x.pods, 0))[0]!;
    expect(shortLane(picture, null).lane.services).not.toContain(service);
    expect(shortLane(picture, connectedParts(index, `app:${service.apps[0]!.app}`)).lane.services).toContain(service);
    const needy = picture.lane.services.filter((s) => s.attention !== null);
    expect(shortLane(picture, null).lane.services).toEqual(expect.arrayContaining(needy));
  });

  it('stays the same object when nothing is left out', () => {
    const small = look(mid).picture;
    expect(shortLane(small, null)).toBe(small);
  });

  it('has only parts that need attention or are picked in a large cluster, and the key says the rest', () => {
    const map = reduced(clusterMap(manyNodes(120)), 'nodes');
    const large = look(map);
    const [way] = large.picture.lane.services;
    expect(shortLane(large.picture, null).lane.services.every((s) => s.attention === 'next_upgrade')).toBe(true);
    const short = shortLane(large.picture, new Set([`way:${way!.key}` as const]));
    expect(short.lane.services).toContain(way);
    expect(leftOut(map, short).map((row) => row.text)).toContainEqual(expect.stringMatching(/ more services or ingresses/));
  });
});

describe('the number of columns', () => {
  it('counts with the sizes that the styles use', () => {
    const styles = readFileSync('src/views/map/map.scss', 'utf-8');
    const sizes = new Map([...styles.matchAll(/^\$(\w+): (\d+)px;/gm)].map(([, name, px]) => [name, Number(px)]));
    for (const [name, px] of Object.entries(SIZES)) expect([name, sizes.get(name)]).toEqual([name, px]);
  });

  it('gives a long lane columns of its own, but not a short one', () => {
    const { boxes } = look(mid).picture;
    expect(columnsFor(boxes, 11, { width: 1600, height: 900 }, ZOOM).lane).toBe(1);
    expect(columnsFor(boxes, 60, { width: 1600, height: 900 }, ZOOM).lane).toBeGreaterThan(1);
  });

  it('lets the reader move up and down only when not everything fits', () => {
    const { boxes } = look(clusterMap(manyNodes(60))).picture;
    const columns = columnsFor(boxes, 40, { width: 1000, height: 500 }, ZOOM).boxes;
    expect(columns).toBeGreaterThan(5);
    expect((SIZES.lane + SIZES.way + columns * (SIZES.box + SIZES.gap)) * ZOOM.min).toBeLessThanOrEqual(1000);
  });

  it('follows the room and the number of boxes', () => {
    const four = look(mid).picture.boxes;
    expect(columnsFor(four, 12, { width: 1000, height: 640 }, ZOOM).boxes).toBeGreaterThanOrEqual(2);
    expect(columnsFor(four.slice(0, 1), 5, { width: 1000, height: 640 }, ZOOM)).toEqual({ boxes: 1, lane: 1 });
    const sixty = look(clusterMap(manyNodes(60))).picture.boxes;
    expect(columnsFor(sixty, 40, { width: 1900, height: 900 }, ZOOM).boxes).toBeGreaterThan(columnsFor(sixty, 40, { width: 800, height: 900 }, ZOOM).boxes);
  });
});

describe('search', () => {
  it('finds parts by a piece of their name or address', () => {
    const { index } = look(mid);
    expect(findParts(index, 'example.com')).toEqual(['way:networking.k8s.io/Ingress/shop/shop']);
    expect(findParts(index, 'PINNED')).toEqual([`app:${PINNED}`, BUDGET, 'pod:kp-e2e/pinned-0']);
    expect(findParts(index, ' ')).toEqual([]);
  });
});
