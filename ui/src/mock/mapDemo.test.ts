import { describe, expect, it } from 'vitest';

import type { ClusterMap, MapNodeList, MapPodList } from '../api/types';
import { answer, compileRoutes } from '../test/routes';
import { behindOfMap, mapRoutes } from './mapDemo';

const routes = compileRoutes(mapRoutes('r_demo'));
const get = (path: string, headers: Record<string, string> = {}) => answer(routes, 'GET', new URL(path, 'http://localhost'), undefined, new Headers(headers));
const show = async (cluster: string) => {
  expect(await get(`/api/mock/map?show=${cluster}`)).toMatchObject({ status: 302, headers: { Location: '/map' } });
  return (await get('/api/v1/map')).body as ClusterMap;
};

describe('the demo clusters of the map', () => {
  it('are switched by an address, each at its level', async () => {
    expect((await show('upgrade')).upgrade).toMatchObject({ to_version: '1.34', upgraded: 2, pending: 2 });
    expect((await show('s1')).selections).toMatchObject([{ before_count: 1, after_count: 0, attention: 'next_upgrade' }]);
    const full = await show('full');
    expect(full).toMatchObject({ level: 'pods', totals: { nodes: 60 } });
    expect(full.pods.length).toBeGreaterThanOrEqual(1500);
    expect(await show('nodes')).toMatchObject({ level: 'nodes', totals: { nodes: 240 } });
    expect(await show('lost')).toMatchObject({ behind: { all: true }, upgrade: { to_version: '1.34' } });
    expect(behindOfMap()).toMatchObject({ all: true });
    await show('upgrade');
    expect(behindOfMap()).toBeNull();
    expect((await get('/api/mock/map?show=other')).status).toBe(400);
  });

  it('answer like core: a revision, 304 when nothing changed, and the pods and nodes of a large one', async () => {
    const map = await show('groups');
    expect(map.level).toBe('groups');
    expect((await get('/api/v1/map', { 'If-None-Match': `"${map.revision}"` })).status).toBe(304);
    const [group] = map.groups;
    const nodes = (await get(`/api/v1/map/nodes?group=${encodeURIComponent(group!.key)}`)).body as MapNodeList;
    expect(nodes.items).toHaveLength(group!.nodes);
    const pods = (await get(`/api/v1/map/pods?node=${nodes.items[0]!.name}`)).body as MapPodList;
    expect(pods.items.every((p) => p.node === nodes.items[0]!.name)).toBe(true);
    expect((await get('/api/v1/map/pods')).status).toBe(400);
  });
});
