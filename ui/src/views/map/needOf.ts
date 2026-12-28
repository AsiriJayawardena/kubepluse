import { partKey, partKind, type MapIndex, type PartId } from './mapModel';
import { appSign, guardKind, guardLabel, nodeSign, podsWords, wayLabel, wayReady, type Label } from './mapWords';

/** An entry of "Needs attention": what it is, and what is wrong with it in a word. */
export function needOf(index: MapIndex, id: PartId): { title: string; second: string; label: Label | null } | null {
  const key = partKey(id);
  const asLabel = (sign: { state: Label['state']; word: string }): Label => ({ state: sign.state, label: sign.word });
  switch (partKind(id)) {
    case 'node': {
      const node = index.nodes.get(key);
      return node ? { title: node.name, second: `Node, ${podsWords(node.pods, index.podsRead)}`, label: asLabel(nodeSign(node)) } : null;
    }
    case 'app': {
      const app = index.apps.get(key);
      return app ? { title: app.name, second: `${app.namespace}, ${app.kind}`, label: asLabel(appSign(app)) } : null;
    }
    case 'way': {
      const way = index.ways.get(key);
      return way ? { title: way.name, second: `${way.namespace}, ${wayReady(way)}`, label: wayLabel(way) } : null;
    }
    case 'guard': {
      const guard = index.guards.get(key);
      return guard ? { title: guard.name, second: guardKind(guard), label: guardLabel(guard) } : null;
    }
    default:
      return null;
  }
}
