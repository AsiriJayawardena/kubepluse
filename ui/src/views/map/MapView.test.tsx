import type { QueryClient } from '@tanstack/react-query';
import { act, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { queryKeys } from '../../api/queryKeys';
import type { ClusterMap } from '../../api/types';
import { stubAnimations } from '../../test/animations';
import { never, problem, type Routes } from '../../test/api';
import { criticalFinding, pdbFinding } from '../../test/fixtures';
import { S14_INCIDENT_ID, S15_INCIDENT_ID } from '../../test/incidentFixtures';
import { beforeS1, clusterMap, manyNodes, midUpgrade, reduced, type MapSpec } from '../../test/mapFixtures';
import { stubMapLayout } from '../../test/mapLayout';
import { setReducedMotion, setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';

/** Two of four nodes upgraded, a drain held up, a node that does not answer, an image that is not there. */
const spec = () =>
  midUpgrade('', {
    webIncident: { id: S14_INCIDENT_ID, type: 'image_pull', severity: 'critical' },
    nodeIncident: { id: S15_INCIDENT_ID, type: 'node_down', severity: 'high' },
    budgetFinding: { id: pdbFinding.id, kb_id: pdbFinding.kb_id, severity: 'medium' },
    rolloutId: 'r_1',
  });

/** The same cluster a moment later: one more pod of an app. */
function withPod(app: string, node: string): MapSpec {
  const next = spec();
  return { ...next, apps: next.apps.map((a) => (a.key === app ? { ...a, pods: [...a.pods, { node, state: 'starting' as const, minutesOld: 0 }] } : a)) };
}

const WEB = 'apps/Deployment/shop/web';
const FAILING = /^Pod of web on worker: image cannot be pulled/;

/** Asks core again, and waits until the page has drawn the answer. */
async function refresh(queryClient: QueryClient) {
  await act(async () => {
    await queryClient.refetchQueries({ queryKey: queryKeys.map.all });
    await new Promise((done) => setTimeout(done, 0));
  });
}

async function open(path = '/map', map: ClusterMap = clusterMap(spec()), api: Routes = {}) {
  const view = renderRoute(path, { api: { 'GET /api/v1/map': { body: map }, ...api } });
  await screen.findByRole('group', { name: 'Cluster map' });
  const answer = async (next: ClusterMap) => {
    view.api.use({ 'GET /api/v1/map': { body: next } });
    await refresh(view.queryClient);
  };
  return { ...view, answer, address: () => view.router.state.location.search };
}

const box = (name: string) => screen.getByRole('group', { name });
const part = (name: string | RegExp) => screen.getByRole('button', { name });
const frame = () => {
  const element = document.querySelector<HTMLElement>('.kp-map__frame');
  if (!element) throw new Error('no canvas');
  return element;
};
/** Where the picture stands in its frame. */
const transform = () => {
  const [x = 0, y = 0, k = 1] = [...(document.querySelector<HTMLElement>('.kp-map__world')?.style.transform ?? '').matchAll(/-?[\d.]+/g)].map(Number);
  return { x, y, k };
};
const tabStops = () => frame().querySelectorAll('[data-part][tabindex="0"]');

beforeEach(stubMapLayout);

describe('MapView', () => {
  it('draws the nodes with their pods, what reaches them and what guards them', async () => {
    await open();
    expect(screen.getByRole('heading', { level: 1, name: 'Cluster map' })).toBeInTheDocument();
    const worker = within(box('Node worker'));
    expect(worker.getByRole('button', { name: FAILING })).toBeInTheDocument();
    expect(worker.getAllByRole('button', { name: /^Pod of batch on worker: ready/ })).toHaveLength(2);
    expect(within(box('Node worker2')).getByText('Not ready')).toBeInTheDocument();
    expect(within(box('Waiting for a node')).getByRole('button', { name: /^Pod of reports without a node/ })).toBeInTheDocument();
    expect(within(box('Services')).getByRole('button', { name: /^Service reports in data: nothing answers/ })).toBeInTheDocument();
    expect(within(box('Guards')).getByText('Holds up worker3')).toBeInTheDocument();

    expect(screen.getByRole('status', { name: '' })).toHaveTextContent('Upgrade to 1.34: 2 of 4 nodes done.');
    const key = within(box('Key'));
    expect(key.getByText('Failing, not ready, no node found')).toBeInTheDocument();
    expect(key.getByText('Not drawn: Secrets, volumes, network policies, traffic')).toBeInTheDocument();
  });

  it('opens the details of a picked part, in the words core stored', async () => {
    const { user, address } = await open();
    await user.click(part(FAILING));

    const details = within(await screen.findByRole('region', { name: /^web-/ }));
    expect(details.getByText('Image cannot be pulled')).toBeInTheDocument();
    expect(details.getByText('ImagePullBackOff')).toBeInTheDocument();
    expect(await details.findByText(/^Likely cause: the image or tag doesn't exist/)).toBeInTheDocument();
    expect(details.getByRole('link', { name: 'Open the incident' })).toHaveAttribute('href', `/incidents/${S14_INCIDENT_ID}`);
    expect(address()).toMatch(/^\?pick=pod:shop\/web-/);

    // What it is connected to stays lit, the rest steps back.
    expect(part(FAILING)).toHaveAttribute('aria-pressed', 'true');
    expect(frame()).toHaveAttribute('data-dim');
    expect(part(/^Service web in shop/)).toHaveAttribute('data-lit');
    expect(part(/^Service db in shop/)).not.toHaveAttribute('data-lit');

    // An entry of "Connected to" leads on, and its name takes the focus.
    await user.click(details.getByRole('button', { name: /^worker/ }));
    expect(await screen.findByRole('heading', { level: 2, name: 'worker' })).toHaveFocus();
    expect(address()).toBe('?pick=node:worker');

    await user.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByRole('region', { name: 'worker' })).not.toBeInTheDocument());
    expect(address()).toBe('');
    expect(frame()).not.toHaveAttribute('data-dim');
  });

  it('says that there is no incident yet instead of guessing a cause', async () => {
    const { user } = await open();
    await user.click(part(/^Pod of reports without a node/));
    const details = within(await screen.findByRole('region', { name: /^reports-/ }));
    expect(details.getByText('No node found')).toBeInTheDocument();
    expect(details.getByText('No incident yet.')).toBeInTheDocument();
    expect(details.queryByText(/likely cause/i)).not.toBeInTheDocument();
    // What the scheduler wrote is a fact, and shows as it is.
    expect(details.getByText(/^0\/4 nodes are available/)).toBeInTheDocument();
  });

  it('shows the setting that would lose its node, with the stored finding', async () => {
    const { user } = await open('/map', clusterMap(beforeS1({ id: criticalFinding.id, kb_id: criticalFinding.kb_id, severity: 'critical' })));
    const setting = within(box('Settings that pick nodes')).getByRole('button', { name: /^BGPPeer peer-with-route-reflectors: picks 1 node today, none after/ });
    expect(setting).toHaveTextContent('Picks 1 node today, none after the upgrade to 1.24.');
    expect(document.querySelectorAll('.kp-map__line--lost')).toHaveLength(1);
    expect(box('Key')).toHaveTextContent('A setting would lose this node');
    await user.click(setting);
    const details = within(await screen.findByRole('region', { name: 'peer-with-route-reflectors' }));
    expect(await details.findByText(criticalFinding.message)).toBeInTheDocument();
    expect(details.getByRole('link', { name: 'Open the finding' })).toHaveAttribute('href', `/findings/${criticalFinding.id}`);
  });
});

describe('the address', () => {
  it('holds the view, and opens a picked part', async () => {
    const { user, address } = await open('/map?by=app&ns=shop&pick=way:/Service/shop/web');
    expect(await screen.findByRole('region', { name: 'web' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'By app' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('combobox', { name: 'Namespace' })).toHaveValue('shop');
    expect(box('Namespace shop')).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Namespace data' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: 'Only problems' }));
    expect(address()).toBe('?by=app&ns=shop&problems=1&pick=way:/Service/shop/web');
  });

  it('says when the picked part has gone', async () => {
    await open('/map?pick=pod:shop/web-gone');
    const details = within(await screen.findByRole('region', { name: 'web-gone' }));
    expect(details.getByText('No longer in the cluster.')).toBeInTheDocument();
    expect(frame()).not.toHaveAttribute('data-dim');
  });

  it('offers to clear the filters that hide the picked part', async () => {
    const { user, address } = await open('/map?ns=shop&pick=app:apps/Deployment/data/reports');
    const details = within(await screen.findByRole('region', { name: 'reports' }));
    expect(details.getByText(/^The filters hide this part/)).toBeInTheDocument();
    await user.click(details.getByRole('button', { name: 'Clear the filters' }));
    expect(address()).toBe('?pick=app:apps/Deployment/data/reports');
    expect(screen.queryByText(/^The filters hide this part/)).not.toBeInTheDocument();
  });

  it('says so when the filters leave nothing', async () => {
    const { user, address } = await open('/map?ns=nowhere');
    expect(screen.getByText('Nothing to draw')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Clear the filters' }));
    expect(address()).toBe('');
    expect(box('Node worker')).toBeInTheDocument();
  });
});

describe('the keyboard', () => {
  it('has one tab stop, and moves between the parts with the arrow keys', async () => {
    const { user, address } = await open();
    expect(tabStops()).toHaveLength(1);
    act(() => part(/^Ingress shop.example.com/).focus());
    await user.keyboard('{ArrowDown}');
    expect(part(/^Service reports in data/)).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    expect(box('Node control-plane')).toContainElement(document.activeElement as HTMLElement);
    await user.keyboard('{Home}');
    expect(part(/^Node control-plane/)).toHaveFocus();
    await user.keyboard('{End}');
    expect(box('Node control-plane')).toContainElement(document.activeElement as HTMLElement);
    expect(part(/^Node control-plane/)).not.toHaveFocus();
    expect(tabStops()).toHaveLength(1);
    expect(tabStops()[0]).toHaveFocus();

    await user.keyboard('{Home}{Enter}');
    expect(address()).toBe('?pick=node:control-plane');
    await user.keyboard('{Escape}');
    expect(address()).toBe('');
    expect(part(/^Node control-plane/)).toHaveFocus();
  });

  it('zooms with plus and minus, and shows everything with zero', async () => {
    const { user } = await open();
    const fitted = transform();
    act(() => part(/^Service web in shop/).focus());
    await user.keyboard('+');
    expect(transform().k).toBeCloseTo(fitted.k * 1.3, 3);
    await user.keyboard('-');
    expect(transform().k).toBeCloseTo(fitted.k, 3);
    await user.keyboard('-0');
    expect(transform()).toEqual(fitted);
  });

  it('explains itself once, for screen readers', async () => {
    await open();
    expect(frame()).toHaveAccessibleDescription(/^Arrow keys move between the parts/);
    // The panel says what is connected; the lines are for the eye.
    expect(document.querySelector('.kp-map__lines')).toHaveAttribute('aria-hidden', 'true');
  });
});

describe('live changes', () => {
  const pods = () => within(box('Node worker')).queryAllByRole('button', { name: /^Pod of web on worker/ });

  it('wait in the box under the pointer until the pointer leaves', async () => {
    const { user, answer } = await open();
    await user.hover(part(/^Node worker: /));
    await answer(clusterMap(withPod(WEB, 'worker')));
    expect(pods()).toHaveLength(2);
    await user.hover(part(/^Node worker3: /));
    await waitFor(() => expect(pods()).toHaveLength(3));
  });

  it('move the map, not the box under the pointer', async () => {
    const { user, answer } = await open();
    const before = transform();
    await user.hover(part(/^Node worker3: /));
    const next = spec();
    // A node that sorts before it: its box comes in, and all after it step on by one.
    await answer(clusterMap({ ...next, nodes: [...next.nodes, { name: 'worker1', version: 'v1.34.0' }] }));
    expect(box('Node worker1')).toBeInTheDocument();
    expect(transform().x).toBeCloseTo(before.x - 400 * before.k, 1);
  });

  it('glide, but not when the reader wants less motion', async () => {
    const { played } = stubAnimations();
    const { answer } = await open();
    played.length = 0;
    await answer(clusterMap(withPod(WEB, 'worker3')));
    expect(played.length).toBeGreaterThan(0);
    expect(played.every((p) => p.options.duration === 240)).toBe(true);

    act(() => setReducedMotion(true));
    played.length = 0;
    await answer(clusterMap(withPod('apps/Deployment/shop/batch', 'worker3')));
    expect(within(box('Node worker3')).getByRole('button', { name: /^Pod of batch on worker3/ })).toBeInTheDocument();
    expect(played).toHaveLength(0);
  });

  it('change nothing when core answers the same revision', async () => {
    const { answer } = await open();
    const square = part(FAILING);
    const { played } = stubAnimations();
    await answer(clusterMap(spec()));
    expect(part(FAILING)).toBe(square);
    expect(played).toHaveLength(0);
  });
});

describe('another view', () => {
  it('lets each square glide to its new place, then shows the lines', async () => {
    const { played } = stubAnimations();
    const { user } = await open();
    played.length = 0;
    await user.click(screen.getByRole('tab', { name: 'By app' }));
    expect(box('Namespace shop')).toBeInTheDocument();
    const squares = played.filter((p) => p.element.classList.contains('kp-map__square'));
    expect(squares.length).toBeGreaterThan(20);
    expect(squares.every((p) => p.options.duration === 400)).toBe(true);
    expect(played.filter((p) => p.element.classList.contains('kp-map__lines'))).toHaveLength(1);
  });
});

describe('search', () => {
  it('lights up what it finds, and Enter opens the first', async () => {
    const { user, address } = await open();
    const field = screen.getByRole('searchbox', { name: 'Find an app, service or node' });
    await user.type(field, 'pinned');
    expect(await screen.findByText('3 parts found. Enter opens the first.')).toBeInTheDocument();
    expect(part(/pinned.*disruption budget|disruption budget pinned/i)).toHaveAttribute('data-lit');
    expect(part(/^Service web in shop/)).not.toHaveAttribute('data-lit');
    await user.keyboard('{Enter}');
    expect(address()).toBe('?pick=app:apps/StatefulSet/kp-e2e/pinned');
    expect(field).toHaveValue('');

    await user.type(field, 'zzz');
    expect(await screen.findByText('Nothing on the map has that name.')).toBeInTheDocument();
  });
});

describe('large clusters', () => {
  it('show one square per node, and the pods of a picked one', async () => {
    const whole = clusterMap(manyNodes(120));
    const wanted = whole.nodes[0]!.name;
    const pods = whole.pods.filter((p) => p.node === wanted);
    const { user, api } = await open('/map', reduced(whole, 'nodes'), { 'GET /api/v1/map/pods': { body: { items: pods, next_cursor: null } } });
    expect(frame().querySelectorAll('[data-square]')).toHaveLength(120);
    await user.click(part(new RegExp(`^Node ${wanted}: `)));
    const squares = await screen.findByRole('group', { name: 'Pods' });
    expect(within(squares).getAllByRole('button')).toHaveLength(pods.length);
    expect(api.callsTo('GET', '/api/v1/map/pods')[0]?.searchParams.get('node')).toBe(wanted);

    // The map holds no healthy pods, so the picked one comes from that list.
    await user.click(within(squares).getAllByRole('button')[0]!);
    expect(await screen.findByRole('region', { name: pods.map((p) => p.name).find((name) => name === screen.getByRole('heading', { level: 2, name: /-/ }).textContent) })).toBeInTheDocument();
  });

  it('open a group into its nodes', async () => {
    const whole = clusterMap(manyNodes(600, 10));
    const map = reduced(whole, 'groups');
    const nodesOf = (group: string | null) => whole.nodes.filter((n) => `${n.zone ?? ''}/${n.pool ?? ''}` === group);
    const { user } = await open('/map', map, { 'GET /api/v1/map/nodes': ({ query }) => ({ body: { items: nodesOf(query.get('group')), next_cursor: null } }) });
    expect(frame().querySelectorAll('[data-square]')).toHaveLength(0);
    await user.click(within(frame()).getByRole('button', { name: /^Zone a, pool general/ }));
    await waitFor(() => expect(frame().querySelectorAll('[data-square]')).toHaveLength(nodesOf('a/general').length));
    expect(box('Key')).toHaveTextContent(/more apps: open Workloads/);
  });
});

describe('states', () => {
  it('shows a skeleton while loading', async () => {
    renderRoute('/map', { api: { 'GET /api/v1/map': never } });
    expect(await screen.findByRole('status', { name: 'Loading the map' })).toBeInTheDocument();
  });

  it('says what failed, and offers to try again', async () => {
    const { api, user } = renderRoute('/map', { api: { 'GET /api/v1/map': problem(503, 'not-ready', 'core has no cluster view yet') } });
    expect(await screen.findByText('Could not load the map')).toBeInTheDocument();
    api.use({ 'GET /api/v1/map': { body: clusterMap(spec()) } });
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('group', { name: 'Node worker' })).toBeInTheDocument();
  });

  it('keeps the last map when a refresh fails', async () => {
    const { api, queryClient } = await open();
    api.use({ 'GET /api/v1/map': problem(500, 'internal', 'boom') });
    await refresh(queryClient);
    expect(await screen.findByText('Showing stale data')).toBeInTheDocument();
    expect(part(FAILING)).toBeInTheDocument();
  });

  it('names what core could not read, and says when it is still reading', async () => {
    await open('/map', clusterMap({ ...spec(), unread: ['ingresses.networking.k8s.io'], synced: false }));
    expect(screen.getByText('KubePulse is still reading the cluster')).toBeInTheDocument();
    expect(screen.getByText('Ingresses could not be read, so ways from outside may be missing.')).toBeInTheDocument();
  });
});

describe('below md', () => {
  beforeEach(() => setViewportWidth(360));

  it('is a list with the problems first, and no canvas', async () => {
    const { user, address } = await open();
    expect(document.querySelector('.kp-map__frame')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Zoom in' })).not.toBeInTheDocument();
    const headings = within(screen.getByRole('main')).getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(headings.slice(0, 3)).toEqual(['Needs attention', 'Before the next upgrade', 'Nodes']);
    const [first] = screen.getAllByRole('button', { name: /^web, shop, Deployment/ });
    await user.click(first!);
    // The sheet comes after the whole list, so it takes the focus and gives it back.
    expect(await screen.findByRole('heading', { level: 2, name: 'web' })).toHaveFocus();
    expect(address()).toBe(`?pick=app:${WEB}`);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('region', { name: 'web' })).not.toBeInTheDocument());
    expect(first).toHaveFocus();
  });
});
